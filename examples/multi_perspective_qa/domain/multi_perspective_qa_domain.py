"""多视角并发软件验收委员会纯业务蓝图（Pure PIM，基于 RFC-0013 三大运行态原语）。

将“五路正交并发黑盒验收 + 独立只读盲区质询官（Meta-Auditor）双层棘轮”本身建模为
一个标准神经-符号组织本体论：
* 5 路独立黑盒评委（业务流程 / 交互体验 / 权限合规 / 并发混沌 / 架构契约）既可由人类在工作台办理，
  也可由外部异构 Agent 通过 A2A + MCP 短期租约并发入驻；
* 同轮 5 路评委严格按视角槽位（`perspective`）实行背靠背数据隔离，互相不可偷看进度与缺陷；
* 内核级汇合栅栏（`WorkItemGroup`, `policy="ALL"`）待全部 5 路回执收齐后，原子单次唤醒独立盲区质询官；
* 业务红线（`@invariant`）从物理上禁止栅栏未齐或存在未关闭 P0/P1 阻断缺陷时提前签字放行（`SIGN_OFF`）。
"""

from __future__ import annotations

from datetime import timedelta
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field

from openontology import (
    Actor,
    AttachmentRef,
    Entity,
    InvariantError,
    Ontology,
    ReadContext,
    Ref,
    Role,
    Service,
    TxContext,
    WorkItem,
    WorkItemGroup,
    action,
    field,
    objective,
    op,
    sop,
)

multi_perspective_qa = Ontology(
    "multi_perspective_qa",
    description="多视角并发软件验收委员会（五路背靠背黑盒评审 + 汇合栅栏 + 独立盲区质询官终审签字）",
)

_DEFAULT_PERSPECTIVES = ("biz", "ux", "authz", "chaos", "arch")
_PERSPECTIVE_LABELS = {
    "biz": "业务流程与闭环视角",
    "ux": "交互体验与视觉呈现视角",
    "authz": "权限隔离与合规安全视角",
    "chaos": "并发压测与崩溃恢复视角",
    "arch": "架构边界与契约一致性视角",
}


class ProbeVerdictPayload(BaseModel):
    """单路黑盒评委提交的结构化验收结论回执。"""

    verdict: Literal["PASS", "FAIL"] = Field(description="本视角裁决（PASS 通过 / FAIL 不通过）")
    p0_count: int = Field(default=0, ge=0, description="本视角发现的 P0 阻断缺陷数")
    p1_count: int = Field(default=0, ge=0, description="本视角发现的 P1 严重缺陷数")
    evidence_summary: str = Field(min_length=1, description="物理复现与验证证据摘要")
    proof_screenshot: AttachmentRef | None = Field(default=None, description="关键实测截图凭证")


@multi_perspective_qa.entity(kind="master")
class ReleaseTarget(Entity):
    """待验收交付版本档案：登记需接受多视角委员会验收的版本与复测轮次上限。"""

    __state_labels__ = {
        "PENDING": "待发起验收",
        "IN_REVIEW": "多视角验收中",
        "SIGNED_OFF": "已终审签字放行",
        "HALTED": "已中止验收",
    }
    __transitions__ = {
        "PENDING": ("IN_REVIEW", "HALTED"),
        "IN_REVIEW": ("IN_REVIEW", "SIGNED_OFF", "HALTED"),
        "SIGNED_OFF": (),
        "HALTED": (),
    }

    target_id: str = field(primary_key=True, auto_generate=True, id_prefix="REL-", description="版本档案编号")
    project_name: str = field(description="交付项目名称")
    commit_sha: str = field(description="待验收代码版本号")
    entry_url: str = field(default="", description="实测访问入口地址")
    active_round: int = field(default=0, description="已发起验收轮次")
    max_rounds: int = field(default=3, description="最大允许复测轮次")
    status: str = field(default="PENDING", index=True, description="版本验收状态")
    halt_reason: str = field(default="", description="中止原因说明")

    @action(roles=("ReleaseCoordinator",), description="中止当前版本验收")
    def halt(
        self,
        *,
        reason: Annotated[str, field(description="中止验收原因说明")],
    ) -> None:
        if self.status not in ("PENDING", "IN_REVIEW"):
            raise InvariantError(f"当前状态 {self.status!r} 不允许中止验收", code="RELEASE_NOT_ACTIVE")
        if not str(reason or "").strip():
            raise InvariantError("中止验收必须填写明确原因", code="EMPTY_HALT_REASON")
        self.status = "HALTED"
        self.halt_reason = str(reason).strip()


@multi_perspective_qa.entity(kind="document")
class AcceptanceCampaign(Entity):
    """单轮多视角并发验收战役：关联 1 个并发汇合栅栏与多路背靠背评委待办。"""

    __state_labels__ = {
        "PROBING": "多路并行探查中",
        "VETO_BACKFILL": "否决退回补洞",
        "SIGNED_OFF": "终审签字放行",
    }
    __transitions__ = {
        "PROBING": ("VETO_BACKFILL", "SIGNED_OFF"),
        "VETO_BACKFILL": (),
        "SIGNED_OFF": (),
    }

    campaign_id: str = field(primary_key=True, auto_generate=True, id_prefix="CMP-", description="验收战役编号")
    target_id: Ref[ReleaseTarget] = field(description="所属待验收版本")
    round_no: int = field(default=1, description="本轮次序号")
    group_id: str = field(default="", index=True, description="关联汇合栅栏编号")
    perspectives_csv: str = field(default="biz,ux,authz,chaos,arch", description="参与并发验收视角清单")
    status: str = field(default="PROBING", index=True, description="本轮战役裁决状态")
    verdict_summary: str = field(default="", description="独立盲区质询官终审摘要")

    @action(roles=("BlindSpotAuditor",), description="终审签字放行（SIGN_OFF）")
    def sign_off(
        self,
        tx: TxContext,
        *,
        summary: Annotated[str, field(description="终审放行结论说明")] = "全部视角通过且零阻断缺陷，正式核准放行",
    ) -> None:
        if self.status != "PROBING":
            raise InvariantError(f"战役 {self.campaign_id} 当前状态 {self.status!r} 不可重复裁决", code="CAMPAIGN_CLOSED")
        if not str(summary or "").strip():
            raise InvariantError("终审放行必须填写结论说明", code="EMPTY_VERDICT_SUMMARY")
        self.status = "SIGNED_OFF"
        self.verdict_summary = str(summary).strip()
        target = tx.require(ReleaseTarget, self.target_id)
        if target.status == "IN_REVIEW":
            target.status = "SIGNED_OFF"

    @action(roles=("BlindSpotAuditor",), description="否决并退回补洞（VETO_BACKFILL）")
    def veto_backfill(
        self,
        *,
        summary: Annotated[str, field(description="退回补洞整改要求说明")],
    ) -> None:
        if self.status != "PROBING":
            raise InvariantError(f"战役 {self.campaign_id} 当前状态 {self.status!r} 不可重复裁决", code="CAMPAIGN_CLOSED")
        if not str(summary or "").strip():
            raise InvariantError("否决退回补洞必须写明阻塞缺陷与整改要求", code="EMPTY_VERDICT_SUMMARY")
        self.status = "VETO_BACKFILL"
        self.verdict_summary = str(summary).strip()


@multi_perspective_qa.entity(kind="document")
class DefectTicket(Entity):
    """黑盒实测缺陷单：按发现视角隔离记录，附带物理复现证据与现场截图凭证。"""

    __state_labels__ = {
        "OPEN": "待修复",
        "VERIFIED": "已复测关闭",
        "WAIVED": "已审批豁免",
    }
    __transitions__ = {
        "OPEN": ("VERIFIED", "WAIVED"),
        "VERIFIED": (),
        "WAIVED": (),
    }

    defect_id: str = field(primary_key=True, auto_generate=True, id_prefix="DEF-", description="缺陷编号")
    campaign_id: Ref[AcceptanceCampaign] = field(description="所属验收战役")
    perspective: str = field(rls_tag=True, index=True, description="发现视角槽位")
    severity: str = field(default="P1", index=True, description="严重级别（P0/P1/P2）")
    title: str = field(description="缺陷标题")
    repro_evidence: str = field(default="", description="物理复现步骤与实测证据")
    screenshot: AttachmentRef | None = field(default=None, description="现场截图凭证")
    status: str = field(default="OPEN", index=True, description="缺陷处理状态")
    closure_note: str = field(default="", description="复测关闭或豁免说明")

    @action(roles=("ReleaseCoordinator",), description="确认缺陷已修复并复测通过")
    def mark_verified(
        self,
        *,
        note: Annotated[str, field(description="复测验证说明")] = "已完成根因修复并沉淀回归测试",
    ) -> None:
        if self.status != "OPEN":
            raise InvariantError(f"缺陷 {self.defect_id} 当前状态 {self.status!r} 不可再次关闭", code="DEFECT_ALREADY_CLOSED")
        self.status = "VERIFIED"
        self.closure_note = str(note or "").strip()

    @action(roles=("BlindSpotAuditor",), description="审批豁免 P2 非阻断缺陷")
    def waive_non_blocker(
        self,
        *,
        reason: Annotated[str, field(description="豁免理由说明")],
    ) -> None:
        if self.status != "OPEN":
            raise InvariantError(f"缺陷 {self.defect_id} 当前状态 {self.status!r} 不可豁免", code="DEFECT_ALREADY_CLOSED")
        if self.severity in ("P0", "P1"):
            raise InvariantError("业务红线严禁豁免 P0/P1 阻断级缺陷，必须根因修复并复测关闭", code="BLOCKER_WAIVE_FORBIDDEN")
        if not str(reason or "").strip():
            raise InvariantError("审批豁免 P2 缺陷必须填写书面理由", code="EMPTY_WAIVE_REASON")
        self.status = "WAIVED"
        self.closure_note = str(reason).strip()


@multi_perspective_qa.entity
class PerspectiveProbeWorkItem(WorkItem):
    """单路独立评委黑盒验收派单：携带视角槽位隔离标签与结构化裁决回执模型。"""

    __tablename__ = "perspective_probe_work_items"
    __result_model__ = ProbeVerdictPayload

    campaign_id: str = field(default="", index=True, description="所属验收战役编号")
    perspective: str = field(default="", index=True, description="独立验收视角标识")


@multi_perspective_qa.service
class QaCommitteeService(Service):
    """多视角验收委员会对外公开查询与质量看板派生指标服务。"""

    public = True

    @op(readonly=True, description="对外查询版本验收进度与终审结果")
    def check_release_verdict(
        self,
        tx: ReadContext,
        target_id: Annotated[str, field(description="待验收版本编号")],
    ) -> dict[str, Any]:
        target = tx.get(ReleaseTarget, target_id)
        if target is None:
            return {"found": False, "target_id": target_id, "message": "未找到对应版本验收档案"}
        campaigns = tx.query(AcceptanceCampaign, target_id=target.target_id)
        latest = max(campaigns, key=lambda c: c.round_no) if campaigns else None
        open_p0 = 0
        open_p1 = 0
        if latest is not None:
            for d in tx.query(DefectTicket, campaign_id=latest.campaign_id, status="OPEN"):
                if d.severity == "P0":
                    open_p0 += 1
                elif d.severity == "P1":
                    open_p1 += 1
        return {
            "found": True,
            "target_id": target.target_id,
            "project_name": target.project_name,
            "commit_sha": target.commit_sha,
            "status": target.status,
            "active_round": target.active_round,
            "max_rounds": target.max_rounds,
            "latest_campaign_id": latest.campaign_id if latest is not None else "",
            "latest_campaign_status": latest.status if latest is not None else "",
            "latest_verdict_summary": latest.verdict_summary if latest is not None else "",
            "open_p0_count": open_p0,
            "open_p1_count": open_p1,
        }

    @op(
        readonly=True,
        kpi=True,
        kpi_unit="项",
        kpi_entity=DefectTicket,
        roles=("ReleaseCoordinator", "BlindSpotAuditor"),
        description="待修复阻断缺陷（P0/P1）",
    )
    def kpi_open_blockers(self, tx: ReadContext) -> int:
        return sum(
            1
            for d in tx.query(DefectTicket, status="OPEN")
            if d.severity in ("P0", "P1")
        )

    @op(
        readonly=True,
        kpi=True,
        kpi_unit="个",
        kpi_entity=ReleaseTarget,
        roles=("ReleaseCoordinator", "BlindSpotAuditor"),
        description="已终审签字放行版本数",
    )
    def kpi_signed_off_releases(self, tx: ReadContext) -> int:
        return len(tx.query(ReleaseTarget, status="SIGNED_OFF"))


@multi_perspective_qa.action(roles=("ReleaseCoordinator",), description="登记待验收版本档案")
def register_release_target(
    tx: TxContext,
    *,
    project_name: Annotated[str, field(description="交付项目名称")],
    commit_sha: Annotated[str, field(description="待验收代码版本号")],
    entry_url: Annotated[str, field(description="实测访问入口地址")] = "",
    max_rounds: Annotated[int, field(description="最大允许复测轮次")] = 3,
    target_id: Annotated[str, field(description="版本档案编号（留空自动生成）")] = "",
) -> str:
    if not str(project_name or "").strip():
        raise InvariantError("交付项目名称不能为空", code="EMPTY_PROJECT_NAME")
    if not str(commit_sha or "").strip():
        raise InvariantError("待验收代码版本号不能为空", code="EMPTY_COMMIT_SHA")
    if max_rounds < 1 or max_rounds > 10:
        raise InvariantError("最大复测轮次必须在 1 到 10 之间", code="INVALID_MAX_ROUNDS")
    tid = str(target_id or "").strip() or tx.next_id(ReleaseTarget, prefix="REL-")
    tx.add(
        ReleaseTarget(
            target_id=tid,
            project_name=str(project_name).strip(),
            commit_sha=str(commit_sha).strip(),
            entry_url=str(entry_url or "").strip(),
            active_round=0,
            max_rounds=int(max_rounds),
            status="PENDING",
        )
    )
    return tid


@multi_perspective_qa.action(roles=("ReleaseCoordinator",), description="发起新一轮多视角并发验收")
def launch_acceptance_round(
    tx: TxContext,
    *,
    target_id: Annotated[str, field(description="待验收版本编号")],
    perspectives_csv: Annotated[str, field(description="参与验收视角（逗号分隔，默认五路全开）")] = "biz,ux,authz,chaos,arch",
    deadline_minutes: Annotated[int, field(description="本轮并发验收超时截止（分钟）")] = 30,
    campaign_id: Annotated[str, field(description="验收战役编号（留空自动生成）")] = "",
) -> str:
    target = tx.require(ReleaseTarget, target_id)
    if target.status in ("SIGNED_OFF", "HALTED"):
        raise InvariantError(f"版本 {target.target_id} 当前状态 {target.status!r} 不可发起新轮验收", code="RELEASE_CLOSED")
    next_round = int(target.active_round) + 1
    if next_round > int(target.max_rounds):
        raise InvariantError(
            f"版本 {target.target_id} 已达最大复测轮次上限（{target.max_rounds} 轮），禁止无限空转",
            code="ROUND_CAP_EXCEEDED",
        )
    if deadline_minutes < 1 or deadline_minutes > 1440:
        raise InvariantError("超时截止时间必须在 1 到 1440 分钟之间", code="INVALID_DEADLINE")

    raw_slots = [s.strip().lower() for s in str(perspectives_csv or "").split(",") if s.strip()]
    slots = list(dict.fromkeys(raw_slots)) or list(_DEFAULT_PERSPECTIVES)

    # Ensure previous PROBING campaign on the same target is already decided before starting next round
    for existing in tx.query(AcceptanceCampaign, target_id=target.target_id, status="PROBING"):
        raise InvariantError(
            f"版本 {target.target_id} 尚有进行中的战役 {existing.campaign_id}，请待终审裁决后再开下一轮",
            code="ACTIVE_CAMPAIGN_EXISTS",
        )

    cid = str(campaign_id or "").strip() or tx.next_id(AcceptanceCampaign, prefix="CMP-")
    gid = f"GRP-{cid}"
    deadline = tx.now + timedelta(minutes=int(deadline_minutes))

    target.active_round = next_round
    target.status = "IN_REVIEW"

    tx.add(
        AcceptanceCampaign(
            campaign_id=cid,
            target_id=target.target_id,
            round_no=next_round,
            group_id=gid,
            perspectives_csv=",".join(slots),
            status="PROBING",
        )
    )
    tx.add(
        WorkItemGroup(
            group_id=gid,
            from_role="ReleaseCoordinator",
            reply_role="BlindSpotAuditor",
            operation="audit_acceptance_campaign",
            policy="ALL",
            require_all_completed=True,
            suppress_member_replies=True,
            cancel_remaining_on_seal=False,
            total_items=len(slots),
            deadline_at=deadline,
        )
    )
    for slot in slots:
        slot_label = _PERSPECTIVE_LABELS.get(slot, f"{slot} 专题视角")
        tx.add(
            PerspectiveProbeWorkItem(
                item_id=f"WI-{cid}-{slot}",
                group_id=gid,
                from_role="ReleaseCoordinator",
                reply_role="BlindSpotAuditor",
                to_target="PerspectiveEvaluator",
                operation="execute_perspective_probe",
                summary=f"第 {next_round} 轮 · {slot_label}独立黑盒探查（{target.project_name}）",
                payload={
                    "campaign_id": cid,
                    "target_id": target.target_id,
                    "project_name": target.project_name,
                    "commit_sha": target.commit_sha,
                    "entry_url": target.entry_url,
                    "round_no": next_round,
                    "perspective": slot,
                    "perspective_label": slot_label,
                },
                rls_scope={"perspective": slot},
                deadline_at=deadline,
                campaign_id=cid,
                perspective=slot,
            )
        )
    return cid


@multi_perspective_qa.action(roles=("PerspectiveEvaluator",), description="登记本视角实测缺陷")
def log_defect_ticket(
    tx: TxContext,
    *,
    campaign_id: Annotated[str, field(description="所属验收战役编号")],
    perspective: Annotated[str, field(description="发现视角槽位")],
    severity: Annotated[str, field(description="严重级别（P0/P1/P2）")],
    title: Annotated[str, field(description="缺陷标题")],
    repro_evidence: Annotated[str, field(description="物理复现步骤与实测证据")] = "",
    screenshot: Annotated[AttachmentRef | None, field(description="现场实拍截图凭证")] = None,
    defect_id: Annotated[str, field(description="缺陷编号（留空自动生成）")] = "",
    actor: Actor | None = None,
) -> str:
    camp = tx.require(AcceptanceCampaign, campaign_id)
    if camp.status != "PROBING":
        raise InvariantError(f"战役 {camp.campaign_id} 已终审封口，不可补录缺陷", code="CAMPAIGN_CLOSED")
    sev = str(severity or "").strip().upper()
    if sev not in ("P0", "P1", "P2"):
        raise InvariantError(f"无效的缺陷级别 {severity!r}（仅允许 P0 / P1 / P2）", code="INVALID_SEVERITY")
    if not str(title or "").strip():
        raise InvariantError("缺陷标题不能为空", code="EMPTY_DEFECT_TITLE")
    clean_slot = str(perspective or "").strip().lower()
    if actor is not None and actor.rls_tags.get("perspective") and actor.rls_tags["perspective"] != clean_slot:
        raise InvariantError("禁止跨视角冒名登记其他评委槽位的缺陷", code="PERSPECTIVE_MISMATCH")
    did = str(defect_id or "").strip() or tx.next_id(DefectTicket, prefix="DEF-")
    tx.add(
        DefectTicket(
            defect_id=did,
            campaign_id=camp.campaign_id,
            perspective=clean_slot,
            severity=sev,
            title=str(title).strip(),
            repro_evidence=str(repro_evidence or "").strip(),
            screenshot=screenshot,
            status="OPEN",
        )
    )
    return did


@multi_perspective_qa.role
class ReleaseCoordinator(Role):
    """验收总控调度岗：登记待验收版本、发起五路并发验收、推进缺陷修复复测与轮次收敛。"""

    allowed_actions = (
        "register_release_target",
        "launch_acceptance_round",
        "ReleaseTarget.halt",
        "DefectTicket.mark_verified",
        "WorkItemGroup.cancel",
    )
    rls_unscoped = True

    @sop(trigger="新版本提测或上一轮被否决退回补洞完成修复后")
    def coordinate_rounds(self) -> str:
        """先核对版本档案与历史阻断缺陷是否已全部复测关闭，再发起新一轮五路并发验收；若达到最大轮次仍未收敛则及时中止上报。"""
        return "核对历史缺陷关闭状态并发起多视角并发验收"


@multi_perspective_qa.role
class PerspectiveEvaluator(Role):
    """独立视角黑盒评委岗：按视角槽位背靠背独立执行真实验证、留存截图证据并提交结构化结论（支持人类或外部 Agent 经 A2A+MCP 入驻）。"""

    allowed_actions = (
        "log_defect_ticket",
        "WorkItem.start",
        "WorkItem.complete",
        "WorkItem.reject",
        "PerspectiveProbeWorkItem.start",
        "PerspectiveProbeWorkItem.complete",
        "PerspectiveProbeWorkItem.reject",
    )

    @sop(trigger="收到本视角黑盒验收派单时")
    def run_independent_probe(self) -> str:
        """仅在本视角隔离范围内开展真实端到端探查；发现问题时登记带截图/复现证据的缺陷单，最后提交结构化裁决回执；绝不窥探其他评委结论。"""
        return "独立完成本视角黑盒验证并提交结构化裁决回执"

    @objective(goal="物理事实优先与零误报")
    def truthfulness(self) -> str:
        """每条 P0/P1 缺陷都必须附带可复现的物理证据或截图，严禁凭空臆测或仅凭口头声明放行。"""
        return "以物理复现和截图为唯一依据"


@multi_perspective_qa.role
class BlindSpotAuditor(Role):
    """独立只读盲区质询官（Meta-Auditor）：五路汇合栅栏封口后单次唤醒，汇总全视角证据与截图并签发唯一生效终审裁决。"""

    allowed_actions = (
        "AcceptanceCampaign.sign_off",
        "AcceptanceCampaign.veto_backfill",
        "DefectTicket.waive_non_blocker",
    )
    rls_unscoped = True

    @sop(trigger="汇合栅栏全部五路回执收齐并触发终审唤醒时")
    def audit_and_verdict(self) -> str:
        """逐一核对五路回执、交叉审阅所有缺陷单与现场截图（必要时调用看图工具查验）；存在任何未闭环 P0/P1 或证据不足时必须否决退回补洞（VETO_BACKFILL），仅当五路全通过且零阻断缺陷时方可签发终审放行（SIGN_OFF）。"""
        return "汇总全视角证据并签发 SIGN_OFF 或 VETO_BACKFILL"


@multi_perspective_qa.role(public=True)
class ReleaseIntakeDesk(Role):
    """对外验收受理服务台：供研发与业务方查询版本验收进度、阻塞缺陷数与终审结论。"""

    staff_roles = ("ReleaseCoordinator",)
    allowed_readonly_services = ("QaCommitteeService.check_release_verdict",)
    allowed_actions = ()

    @sop(trigger="外部团队咨询版本验收进度或终审结果时")
    def answer_status_inquiry(self) -> str:
        """通过公开只读查询服务核实版本验收轮次、待修复阻断缺陷数和终审结论，如实回复来客；绝不泄露内部未公开缺陷细节或代签终审。"""
        return "如实查询并回复版本验收进度与终审状态"


@multi_perspective_qa.invariant(code="SIGNOFF_REQUIRES_BARRIER_AND_ZERO_BLOCKERS")
def inv_signoff_requires_satisfied_barrier_and_zero_blockers(tx: ReadContext) -> None:
    """红线 1：终审签字放行（SIGN_OFF）必须满足五路汇合栅栏已 SATISFIED 且零未关闭 P0/P1 阻断缺陷。"""
    for camp in tx.query(AcceptanceCampaign, status="SIGNED_OFF"):
        grp = tx.get(WorkItemGroup, camp.group_id)
        if grp is None or grp.status != "SATISFIED":
            raise InvariantError(
                f"战役 {camp.campaign_id} 汇合栅栏尚未满足全部通过条件（当前状态：{grp.status if grp else '缺失'}），严禁签发 SIGN_OFF",
                code="BARRIER_NOT_SATISFIED",
            )
        blockers = [
            d.defect_id
            for d in tx.query(DefectTicket, campaign_id=camp.campaign_id, status="OPEN")
            if d.severity in ("P0", "P1")
        ]
        if blockers:
            raise InvariantError(
                f"战役 {camp.campaign_id} 仍存在未关闭的 P0/P1 阻断缺陷 {blockers}，严禁签发 SIGN_OFF",
                code="OPEN_BLOCKING_DEFECTS",
            )


@multi_perspective_qa.invariant(code="ROUND_CAP_AND_RELEASE_CONSISTENCY")
def inv_round_cap_and_release_consistency(tx: ReadContext) -> None:
    """红线 2：单版本验收轮次严禁突破 max_rounds 上限，且已放行版本必须对应至少一轮 SIGNED_OFF 战役。"""
    for target in tx.query(ReleaseTarget):
        if int(target.active_round) > int(target.max_rounds):
            raise InvariantError(
                f"版本 {target.target_id} 轮次 {target.active_round} 超过最大上限 {target.max_rounds}",
                code="ROUND_CAP_EXCEEDED",
            )
        if target.status == "SIGNED_OFF":
            signed = tx.query(AcceptanceCampaign, target_id=target.target_id, status="SIGNED_OFF")
            if not signed:
                raise InvariantError(
                    f"版本 {target.target_id} 缺少正式 SIGNED_OFF 战役记录，禁止直接标为已放行",
                    code="RELEASE_SIGNOFF_UNBACKED",
                )


@multi_perspective_qa.invariant(code="NO_WAIVED_BLOCKERS")
def inv_no_waived_blockers(tx: ReadContext) -> None:
    """红线 3：P0/P1 阻断缺陷绝不允许处于豁免（WAIVED）状态。"""
    for defect in tx.query(DefectTicket, status="WAIVED"):
        if defect.severity in ("P0", "P1"):
            raise InvariantError(
                f"阻断缺陷 {defect.defect_id}（{defect.severity}）禁止豁免",
                code="BLOCKER_WAIVE_FORBIDDEN",
            )
