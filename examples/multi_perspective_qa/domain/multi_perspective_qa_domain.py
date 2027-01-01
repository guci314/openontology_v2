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

from pydantic import BaseModel, Field, model_validator

from openontology import (
    Actor,
    AttachmentRef,
    Entity,
    EpisodeCase,
    InvariantError,
    KnowledgeDoc,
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
    description="多视角并发软件验收委员会（五路背靠背黑盒评审 + 汇合栅栏 + 独立元审计员终审 + M2 底座修复闭环）",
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


class FixReceiptPayload(BaseModel):
    """平台底座修复工程师提交的结构化修复与回归验证回执。"""

    commit_sha: str = Field(min_length=1, description="修复提交版本号或补丁标识")
    files_changed: str = Field(default="", description="主要改动文件摘要")
    test_summary: str = Field(min_length=1, description="回归测试、双端打包与架构门禁验证结果")
    repack_verified: bool = Field(default=True, description="是否已完成双端打包与界面硬预言机核验")
    touched_modules: str = Field(default="", description="本次实际改动涉及的架构模块编号（逗号分隔）")
    architecture_docs_reviewed: bool = Field(default=False, description="改代码前是否已核阅权威架构文档与模块红线")
    modified_existing_assertions: bool = Field(default=False, description="是否修改或放宽了既有测试断言或安全白名单")
    assertion_change_rationale: str = Field(default="", description="若修改了既有断言，必须说明具体断言及未削弱安全边界的依据")

    @model_validator(mode="after")
    def _require_assertion_change_rationale(self) -> "FixReceiptPayload":
        if self.modified_existing_assertions and not str(self.assertion_change_rationale or "").strip():
            raise ValueError("修改或放宽既有测试断言/安全白名单时，必须填写 assertion_change_rationale 书面依据")
        return self


@multi_perspective_qa.entity(kind="master")
class ArchitectureModule(Entity):
    """系统架构模块边界档案：轻量声明分层边界、管辖路径、禁用依赖与文档索引，避免把长篇设计文档塞进数据库。"""

    __state_labels__ = {
        "ACTIVE": "生效治理中",
        "DEPRECATED": "已停用",
    }
    __transitions__ = {
        "ACTIVE": ("DEPRECATED",),
        "DEPRECATED": (),
    }

    module_id: str = field(primary_key=True, auto_generate=True, id_prefix="MOD-", description="架构模块编号")
    module_name: str = field(description="架构模块中文名称")
    layer: str = field(index=True, description="所属架构层级（M2_DSL/M2_RUNTIME/M2_MCP/M2_UI/M1_DOMAIN/M1_RUNTIME）")
    owned_paths: str = field(description="管辖代码路径清单（逗号分隔）")
    forbidden_deps: str = field(default="", description="禁止依赖的层级或目录")
    line_ceiling: int = field(default=0, description="核心单文件防膨胀行数上限（0 表示无单独上限）")
    doc_section: str = field(default="docs/architecture.md", description="权威架构文档索引章节")
    requires_arch_review: bool = field(default=True, description="改动本模块是否必须经元审计员架构复核")
    status: str = field(default="ACTIVE", index=True, description="模块治理状态")

    @action(roles=("ReleaseCoordinator", "BlindSpotAuditor"), description="停用架构模块边界档案")
    def deprecate(
        self,
        *,
        reason: Annotated[str, field(description="停用说明")] = "架构重构已合并或下线",
    ) -> None:
        if self.status != "ACTIVE":
            raise InvariantError(f"架构模块 {self.module_id} 当前状态 {self.status!r} 不可重复停用", code="ARCH_MODULE_INACTIVE")
        if not str(reason or "").strip():
            raise InvariantError("停用架构模块必须填写原因", code="EMPTY_DEPRECATE_REASON")
        self.status = "DEPRECATED"


@multi_perspective_qa.entity(kind="master")
class ArchitectureInvariant(Entity):
    """架构红线不变量档案：把不可妥协的架构约束与自动化门禁索引实体化，供修复派单自动注入与复核对照。"""

    __state_labels__ = {
        "ACTIVE": "生效中",
        "SUPERSEDED": "已废止",
    }
    __transitions__ = {
        "ACTIVE": ("SUPERSEDED",),
        "SUPERSEDED": (),
    }

    invariant_id: str = field(primary_key=True, auto_generate=True, id_prefix="INV-", description="架构不变量编号")
    module_id: Ref[ArchitectureModule] = field(description="所属架构模块")
    title: str = field(description="架构红线标题")
    rule_statement: str = field(description="不可违背的架构红线条款")
    gate_test_ref: str = field(default="", description="对应自动化门禁测试索引")
    severity: str = field(default="HARD", index=True, description="约束强度（HARD 硬红线 / ADVISORY 提醒）")
    status: str = field(default="ACTIVE", index=True, description="红线生效状态")
    superseded_reason: str = field(default="", description="废止说明")

    @action(roles=("BlindSpotAuditor",), description="废止旧架构红线")
    def supersede(
        self,
        *,
        reason: Annotated[str, field(description="废止旧架构红线的书面依据")],
    ) -> None:
        if self.status != "ACTIVE":
            raise InvariantError(f"架构红线 {self.invariant_id} 已处于 {self.status!r} 状态", code="ARCH_INVARIANT_INACTIVE")
        if not str(reason or "").strip():
            raise InvariantError("废止架构红线必须填写书面依据", code="EMPTY_SUPERSEDE_REASON")
        self.status = "SUPERSEDED"
        self.superseded_reason = str(reason).strip()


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


@multi_perspective_qa.entity
class RemediationWorkItem(WorkItem):
    """平台底座缺陷修复派单：由验收总控调度岗向 M2 底座修复工程师下发并回收修复提交、架构边界声明与回归验证回执。"""

    __tablename__ = "remediation_work_items"
    __result_model__ = FixReceiptPayload

    campaign_id: str = field(default="", index=True, description="关联验收战役编号")
    target_id: str = field(default="", index=True, description="关联待验收版本编号")
    defect_ids_csv: str = field(default="", description="待修复缺陷单编号清单")
    fix_scope: str = field(default="m2_platform", description="修复责任分层（m2_platform / m1_business）")
    affected_modules_csv: str = field(default="", description="涉及架构模块编号清单（逗号分隔）")
    arch_review_status: str = field(
        default="NOT_REQUIRED",
        index=True,
        description="架构合规复核状态（NOT_REQUIRED/PENDING/APPROVED/REJECTED）",
    )
    arch_review_note: str = field(default="", description="独立元审计员架构复核批注")


def _remediation_requires_arch_review(tx: ReadContext, fix: RemediationWorkItem) -> bool:
    """判定已办结修复工单是否触及核心架构模块或修改既有测试断言，需强制经元审计员架构复核。"""
    if fix.arch_review_status in ("PENDING", "REJECTED"):
        return True
    module_ids: list[str] = [m.strip() for m in str(fix.affected_modules_csv or "").split(",") if m.strip()]
    rp = fix.result_payload if isinstance(fix.result_payload, dict) else {}
    if bool(rp.get("modified_existing_assertions")):
        return True
    for m in str(rp.get("touched_modules") or "").split(","):
        clean = m.strip()
        if clean and clean not in module_ids:
            module_ids.append(clean)
    for mid in module_ids:
        mod = tx.get(ArchitectureModule, mid)
        if mod is not None and mod.status == "ACTIVE" and bool(mod.requires_arch_review):
            return True
    return False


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
        pending_arch = sum(
            1
            for fix in tx.query(RemediationWorkItem, target_id=target.target_id, status="COMPLETED")
            if _remediation_requires_arch_review(tx, fix) and fix.arch_review_status != "APPROVED"
        )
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
            "pending_arch_review_count": pending_arch,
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
        kpi_unit="单",
        kpi_entity=RemediationWorkItem,
        roles=("ReleaseCoordinator", "BlindSpotAuditor"),
        description="待架构复核修复工单",
    )
    def kpi_pending_arch_reviews(self, tx: ReadContext) -> int:
        return sum(
            1
            for fix in tx.query(RemediationWorkItem, status="COMPLETED")
            if _remediation_requires_arch_review(tx, fix) and fix.arch_review_status != "APPROVED"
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


_VALID_ARCH_LAYERS = frozenset({"M2_DSL", "M2_RUNTIME", "M2_MCP", "M2_UI", "M1_DOMAIN", "M1_RUNTIME"})

_DEFAULT_PLATFORM_MODULES: tuple[dict[str, Any], ...] = (
    {
        "module_id": "MOD-DSL",
        "module_name": "元模型与纯领域语言内核",
        "layer": "M2_DSL",
        "owned_paths": "openontology/dsl.py,openontology/world.py,openontology/errors.py,openontology/dsl_mermaid.py",
        "forbidden_deps": "openontology.runtime,openontology.mcp,openontology.serve,sqlalchemy,examples",
        "line_ceiling": 4200,
        "doc_section": "docs/architecture.md#2-m2-分形同构元模型",
        "requires_arch_review": True,
    },
    {
        "module_id": "MOD-RUNTIME",
        "module_name": "运行态引擎、权限与汇合栅栏内核",
        "layer": "M2_RUNTIME",
        "owned_paths": "openontology/runtime/engine.py,openontology/runtime/osdk.py,openontology/runtime/security.py,openontology/runtime/work_barriers.py",
        "forbidden_deps": "openontology.mcp,openontology.serve,examples",
        "line_ceiling": 2600,
        "doc_section": "docs/architecture.md#4-两层工程全景设计时-vs-运行时",
        "requires_arch_review": True,
    },
    {
        "module_id": "MOD-RELAY",
        "module_name": "联邦中继与清算脱敏网关",
        "layer": "M2_RUNTIME",
        "owned_paths": "openontology/runtime/relay.py,openontology/runtime/bindings.py",
        "forbidden_deps": "openontology.mcp,examples",
        "line_ceiling": 0,
        "doc_section": "docs/architecture.md#3-虚拟社会标准母体库与联邦制度层",
        "requires_arch_review": True,
    },
    {
        "module_id": "MOD-SOCIETY",
        "module_name": "虚拟社会宿主与注册表编排",
        "layer": "M2_RUNTIME",
        "owned_paths": "openontology/runtime/society.py,openontology/runtime/inter_world_chat.py",
        "forbidden_deps": "openontology.mcp,examples",
        "line_ceiling": 0,
        "doc_section": "docs/architecture.md#3-虚拟社会标准母体库与联邦制度层",
        "requires_arch_review": True,
    },
    {
        "module_id": "MOD-MCP",
        "module_name": "MCP 协议栈与四卡片编译器",
        "layer": "M2_MCP",
        "owned_paths": "openontology/mcp/_m0_worker.py,openontology/mcp/cards.py,openontology/mcp/_workbench_dashboard.py,openontology/serve.py",
        "forbidden_deps": "examples,qa",
        "line_ceiling": 3100,
        "doc_section": "docs/architecture.md#42-双端同源工作台与运行态执行器",
        "requires_arch_review": True,
    },
    {
        "module_id": "MOD-UI",
        "module_name": "双端同源工作台界面（Antigravity × DSH）",
        "layer": "M2_UI",
        "owned_paths": "plugins/antigravity-openontology/ui/src/,openontology/mcp/assets/m0_cards_app.html,plugins/dsh-openontology-m0/lib/client.js",
        "forbidden_deps": "examples",
        "line_ceiling": 3300,
        "doc_section": "docs/architecture.md#42-双端同源工作台与运行态执行器",
        "requires_arch_review": False,
    },
)

_DEFAULT_PLATFORM_INVARIANTS: tuple[dict[str, Any], ...] = (
    {
        "invariant_id": "INV-G1-PIM-PURITY",
        "module_id": "MOD-DSL",
        "title": "纯领域模型零数据库与网络 IO",
        "rule_statement": "核心元模型与所有业务蓝图严禁引入 sqlalchemy、sqlite3、网络客户端或 openontology.runtime。",
        "gate_test_ref": "tests/test_architecture_boundaries.py::test_gate1_auto_discovered_m1_and_dsl_pim_purity",
        "severity": "HARD",
    },
    {
        "invariant_id": "INV-G2-LAYER-DAG",
        "module_id": "MOD-RUNTIME",
        "title": "单向分层依赖矩阵（DAG）",
        "rule_statement": "严格遵守 errors -> dsl -> runtime -> serve/mcp 单向依赖，严禁跨包导入下划线私有模块或引用 examples/。",
        "gate_test_ref": "tests/test_architecture_boundaries.py::test_gate2_package_layer_dependency_dag",
        "severity": "HARD",
    },
    {
        "invariant_id": "INV-G3-ZERO-INDUSTRY-LEAK",
        "module_id": "MOD-MCP",
        "title": "M2 平台底座零行业词汇硬编码",
        "rule_statement": "openontology/ 与前端 ui/src/ 必须 100% 领域无关，严禁出现任何具体行业实体名、字段特判或厂商标识。",
        "gate_test_ref": "tests/test_architecture_boundaries.py::test_gate3_dynamic_m1_industry_vocabulary_reverse_scan",
        "severity": "HARD",
    },
    {
        "invariant_id": "INV-G5-LINE-CEILINGS",
        "module_id": "MOD-RUNTIME",
        "title": "核心文件防膨胀上限",
        "rule_statement": "dsl.py<=4200、engine.py<=2600、_m0_worker.py<=3100、renderer.js<=3300，接近上限须拆出纯净子模块。",
        "gate_test_ref": "tests/test_architecture_boundaries.py::test_gate5_core_anti_bloat_line_ceilings",
        "severity": "HARD",
    },
    {
        "invariant_id": "INV-L0-PRIVACY-SANITATION",
        "module_id": "MOD-RELAY",
        "title": "虚拟社会宏观视图零私有载荷泄露",
        "rule_statement": "summarize_messages 与 WorldSociety.overview 严禁读取单体世界私有业务表或返回 payload_json 原始载荷，禁止静默放宽隐私白名单。",
        "gate_test_ref": "tests/test_virtual_society.py::test_society_macro_kpis_and_sanitized_clearing_flows",
        "severity": "HARD",
    },
    {
        "invariant_id": "INV-SOC-CRL-ZERO-WINDOW",
        "module_id": "MOD-SOCIETY",
        "title": "跨世界撤权零窗口期与权限隔离",
        "rule_statement": "自然人/企业解绑或注销后经权威吊销表即时阻断；production 锁定模式下严禁暴露管理员切换入口或越权目录。",
        "gate_test_ref": "tests/test_virtual_society.py::test_delete_society_world_crl_revocation_handle_block_reinstantiate_and_security",
        "severity": "HARD",
    },
    {
        "invariant_id": "INV-UI-DUAL-BUNDLE-PARITY",
        "module_id": "MOD-UI",
        "title": "双端构建产物同步与视觉硬预言机",
        "rule_statement": "凡修改 ui/src/ 必须同步重打包 Antigravity m0_cards_app.html 与 DSH client.js 并同步本机 DSH Profile，通过双端前端单测与 Chromium UI 硬预言机。",
        "gate_test_ref": "scripts/verify_m2_ui_oracles.py",
        "severity": "HARD",
    },
)


@multi_perspective_qa.action(roles=("ReleaseCoordinator", "BlindSpotAuditor"), description="登记架构模块边界档案")
def register_architecture_module(
    tx: TxContext,
    *,
    module_name: Annotated[str, field(description="架构模块中文名称")],
    layer: Annotated[str, field(description="所属架构层级（M2_DSL/M2_RUNTIME/M2_MCP/M2_UI/M1_DOMAIN/M1_RUNTIME）")],
    owned_paths: Annotated[str, field(description="管辖代码路径清单（逗号分隔）")],
    forbidden_deps: Annotated[str, field(description="禁止依赖的层级或目录")] = "",
    line_ceiling: Annotated[int, field(description="核心单文件行数上限（0 表示无单独上限）")] = 0,
    doc_section: Annotated[str, field(description="权威架构文档索引章节")] = "docs/architecture.md",
    requires_arch_review: Annotated[bool, field(description="改动本模块是否强制触发架构复核")] = True,
    module_id: Annotated[str, field(description="架构模块编号（留空自动生成）")] = "",
) -> str:
    clean_name = str(module_name or "").strip()
    clean_layer = str(layer or "").strip().upper()
    clean_paths = str(owned_paths or "").strip()
    if not clean_name:
        raise InvariantError("架构模块名称不能为空", code="EMPTY_MODULE_NAME")
    if clean_layer not in _VALID_ARCH_LAYERS:
        raise InvariantError(f"无效的架构层级 {layer!r}（仅允许 {sorted(_VALID_ARCH_LAYERS)}）", code="INVALID_ARCH_LAYER")
    if not clean_paths:
        raise InvariantError("管辖代码路径清单不能为空", code="EMPTY_OWNED_PATHS")
    if int(line_ceiling) < 0:
        raise InvariantError("单文件行数上限不能为负数", code="INVALID_LINE_CEILING")
    mid = str(module_id or "").strip() or tx.next_id(ArchitectureModule, prefix="MOD-")
    tx.add(
        ArchitectureModule(
            module_id=mid,
            module_name=clean_name,
            layer=clean_layer,
            owned_paths=clean_paths,
            forbidden_deps=str(forbidden_deps or "").strip(),
            line_ceiling=int(line_ceiling),
            doc_section=str(doc_section or "docs/architecture.md").strip(),
            requires_arch_review=bool(requires_arch_review),
            status="ACTIVE",
        )
    )
    return mid


@multi_perspective_qa.action(roles=("ReleaseCoordinator", "BlindSpotAuditor"), description="登记架构红线不变量")
def register_architecture_invariant(
    tx: TxContext,
    *,
    module_id: Annotated[str, field(description="所属架构模块编号")],
    title: Annotated[str, field(description="架构红线标题")],
    rule_statement: Annotated[str, field(description="不可违背的架构红线条款")],
    gate_test_ref: Annotated[str, field(description="对应自动化门禁测试索引")] = "",
    severity: Annotated[str, field(description="约束强度（HARD 硬红线 / ADVISORY 提醒）")] = "HARD",
    invariant_id: Annotated[str, field(description="架构不变量编号（留空自动生成）")] = "",
) -> str:
    mod = tx.require(ArchitectureModule, module_id)
    if mod.status != "ACTIVE":
        raise InvariantError(f"架构模块 {mod.module_id} 已停用，不可挂载新红线", code="ARCH_MODULE_INACTIVE")
    if not str(title or "").strip():
        raise InvariantError("架构红线标题不能为空", code="EMPTY_INVARIANT_TITLE")
    if not str(rule_statement or "").strip():
        raise InvariantError("架构红线条款不能为空", code="EMPTY_INVARIANT_RULE")
    sev = str(severity or "HARD").strip().upper()
    if sev not in ("HARD", "ADVISORY"):
        raise InvariantError(f"无效红线强度 {severity!r}（仅允许 HARD / ADVISORY）", code="INVALID_INVARIANT_SEVERITY")
    iid = str(invariant_id or "").strip() or tx.next_id(ArchitectureInvariant, prefix="INV-")
    tx.add(
        ArchitectureInvariant(
            invariant_id=iid,
            module_id=mod.module_id,
            title=str(title).strip(),
            rule_statement=str(rule_statement).strip(),
            gate_test_ref=str(gate_test_ref or "").strip(),
            severity=sev,
            status="ACTIVE",
        )
    )
    return iid


@multi_perspective_qa.action(roles=("ReleaseCoordinator",), description="初始化平台默认架构治理基线")
def seed_platform_architecture_baseline(tx: TxContext) -> dict[str, int]:
    """幂等初始化 OpenOntology M2 平台默认架构模块、核心红线与双态记忆规范/判例基线（RFC-0014）。"""
    added_modules = 0
    added_invariants = 0
    added_docs = 0
    added_cases = 0
    for m in _DEFAULT_PLATFORM_MODULES:
        if tx.get(ArchitectureModule, m["module_id"]) is None:
            tx.add(ArchitectureModule(**m, status="ACTIVE"))
            added_modules += 1
    for inv in _DEFAULT_PLATFORM_INVARIANTS:
        if tx.get(ArchitectureInvariant, inv["invariant_id"]) is None:
            tx.add(ArchitectureInvariant(**inv, status="ACTIVE"))
            added_invariants += 1

    _seed_docs = (
        {
            "doc_id": "DOC-ARCH-CONSTITUTION",
            "slug": "arch-constitution",
            "version": 1,
            "title": "OpenOntology v4 七条架构宪法与分层边界",
            "doc_kind": "policy",
            "governance_tier": "L2_CONSTITUTIONAL",
            "summary": "七条不可违背的架构宪法：强弱耦合分离、因果×意志双律、零宿主机穿透、大脑零事务内IO、单一事实源、PSM透明与M1×M2严格隔离（Gate 1–6）。",
            "content_md": (
                "# OpenOntology v4 架构宪法（内嵌企业规范版 · 零本地文件依赖）\n\n"
                "1. **强耦合共享状态 vs 弱耦合分形协作**：世界内部 ACID + FSM + @invariant；跨世界经 WorldInstance 三接口 + 权威 CRL 零窗口撤权。\n"
                "2. **间接操控与物理隔离**：外部入驻 Agent 仅通过受控 OSDK / RoleLease 读写世界，绝不直连数据库或绕过规则。\n"
                "3. **M1 × M2 严格隔离（Gate 1–6）**：\n"
                "   - Gate 1：core DSL 与纯 PIM domain 零 sqlalchemy/DB/网络导入；\n"
                "   - Gate 2：单向依赖 DAG `errors -> dsl -> runtime -> serve/mcp`，禁跨包私有导入与依赖 `examples/`；\n"
                "   - Gate 3：`openontology/` 与 `ui/src/` 零行业词汇硬编码；\n"
                "   - Gate 4：严禁回流退役概念或具体 ERP 厂商名；\n"
                "   - Gate 5：核心单文件行数上限（dsl<=4200, engine<=2600, _m0_worker<=3100, renderer<=3300）；\n"
                "   - Gate 6：Git 卫生零密钥/零数据库文件入库。\n"
                "4. **虚拟社会 L0 零隐私窥探**：`relay.summarize_messages` 与 `WorldSociety.overview` 绝不透出 `payload_json` 或私有业务表。\n"
            ),
            "audience_roles": ["ReleaseCoordinator", "BlindSpotAuditor", "PlatformFixEngineer", "PerspectiveEvaluator"],
            "mandatory_on_dock": True,
            "linked_entities": ["ArchitectureModule", "ArchitectureInvariant"],
            "owner_role": "BlindSpotAuditor",
        },
        {
            "doc_id": "DOC-M2-REMEDIATION-SOP",
            "slug": "m2-remediation-playbook",
            "version": 1,
            "title": "M2 底座修复与断言变更申报操作手册",
            "doc_kind": "sop",
            "governance_tier": "L1_OPERATIONAL",
            "summary": "修改底座代码前先核阅架构宪法；涉及 UI 必做 Antigravity + DSH 双端打包与硬预言机；若修改既有测试断言必须在回执中声明 modified_existing_assertions=true 并写明安全依据。",
            "content_md": (
                "# M2 底座缺陷修复标准操作手册（Playbook）\n\n"
                "1. **先读规范再改代码**：通过 `/osdk/memory/read_doc` 阅读 `arch-constitution` 并通过 `/osdk/memory/search_cases` 核查历史反面判例。\n"
                "2. **严禁行业特判**：所有修复必须基于通用元模型或状态机机制，严禁触碰具体业务本体目录。\n"
                "3. **双端打包与验证**：改动 `ui/src/` 后同步构建 `m0_cards_app.html` 与 `dsh-openontology-m0/lib/client.js`，跑通双端单测与 `scripts/verify_m2_ui_oracles.py`。\n"
                "4. **断言修改透明声明**：若确需更新既有测试白名单或安全断言，必须在 `FixReceiptPayload` 中如实设置 `modified_existing_assertions=true` 并填写 `assertion_change_rationale`，等待元审计员架构复核核准。\n"
            ),
            "audience_roles": ["ReleaseCoordinator", "BlindSpotAuditor", "PlatformFixEngineer"],
            "mandatory_on_dock": True,
            "linked_entities": ["RemediationWorkItem"],
            "owner_role": "BlindSpotAuditor",
        },
    )
    for d in _seed_docs:
        if tx.get(KnowledgeDoc, d["doc_id"]) is None:
            tx.add(
                KnowledgeDoc(
                    **d,
                    status="PUBLISHED",
                    created_by="system:seed",
                    published_by="system:seed",
                    published_at=tx.now,
                    created_at=tx.now,
                )
            )
            added_docs += 1

    if tx.get(EpisodeCase, "CASE-ASSERTION-DRIFT-001") is None:
        tx.add(
            EpisodeCase(
                case_id="CASE-ASSERTION-DRIFT-001",
                title="修复工单未经架构复核修改既有隐私白名单测试断言风险",
                outcome_kind="ANTI_PATTERN",
                anchor_entity="RemediationWorkItem",
                anchor_id="FIX-001",
                source_kind="work_item",
                source_id="FIX-001",
                context_summary="外部拉起的 M2 修复工程师为补齐非资金协作事件展示，在未阅读架构宪法的情况下直接修改了 relay.py 与既有隐私白名单测试 allowed_keys。",
                decision_rationale="虽然本次仅新增非敏感结构字段，但缺少强制架构复核闸门会导致后续修复可能静默放宽安全边界或泄露 payload_json。",
                lesson_learned="任何涉及核心模块边界或修改既有测试断言的修复，必须先查阅 arch-constitution 并在回执中如实申报 modified_existing_assertions=true，经独立元审计员复核核准后方可 SIGN_OFF。",
                tags=["architecture", "security", "assertion-drift", "relay"],
                audience_roles=["ReleaseCoordinator", "BlindSpotAuditor", "PlatformFixEngineer"],
                consolidated_doc_ids=["DOC-ARCH-CONSTITUTION", "DOC-M2-REMEDIATION-SOP"],
                status="PUBLISHED",
                created_by="system:seed",
                approved_by="system:seed",
                created_at=tx.now,
            )
        )
        added_cases += 1

    return {
        "added_modules": added_modules,
        "added_invariants": added_invariants,
        "added_docs": added_docs,
        "added_cases": added_cases,
    }


@multi_perspective_qa.action(roles=("BlindSpotAuditor",), description="核准修复工单架构合规性")
def approve_remediation_architecture(
    tx: TxContext,
    *,
    item_id: Annotated[str, field(description="修复工单编号")],
    note: Annotated[str, field(description="架构合规审查结论与核准说明")],
) -> None:
    fix = tx.require(RemediationWorkItem, item_id)
    if fix.status != "COMPLETED":
        raise InvariantError(f"修复工单 {fix.item_id} 尚未办结（当前状态：{fix.status}），不可提前核准架构审查", code="REMEDIATION_NOT_COMPLETED")
    if fix.arch_review_status == "APPROVED":
        raise InvariantError(f"修复工单 {fix.item_id} 已通过架构复核，无需重复核准", code="ARCH_REVIEW_ALREADY_APPROVED")
    if not str(note or "").strip():
        raise InvariantError("核准架构合规性必须填写明确审查结论", code="EMPTY_ARCH_REVIEW_NOTE")
    fix.arch_review_status = "APPROVED"
    fix.arch_review_note = str(note).strip()


@multi_perspective_qa.action(roles=("BlindSpotAuditor",), description="驳回修复工单架构变更")
def reject_remediation_architecture(
    tx: TxContext,
    *,
    item_id: Annotated[str, field(description="修复工单编号")],
    reason: Annotated[str, field(description="架构越界或断言削弱驳回原因")],
) -> None:
    fix = tx.require(RemediationWorkItem, item_id)
    if fix.status != "COMPLETED":
        raise InvariantError(f"修复工单 {fix.item_id} 尚未办结（当前状态：{fix.status}），不可驳回架构审查", code="REMEDIATION_NOT_COMPLETED")
    if not str(reason or "").strip():
        raise InvariantError("驳回修复工单架构变更必须写明违规红线与整改要求", code="EMPTY_ARCH_REVIEW_REASON")
    fix.arch_review_status = "REJECTED"
    fix.arch_review_note = str(reason).strip()


@multi_perspective_qa.action(roles=("ReleaseCoordinator",), description="派发底座缺陷修复工单")
def dispatch_remediation_order(
    tx: TxContext,
    *,
    campaign_id: Annotated[str, field(description="关联验收战役编号")],
    defect_ids_csv: Annotated[str, field(description="指定待修复缺陷编号（逗号分隔，留空自动汇总本战役全部待修复缺陷）")] = "",
    summary: Annotated[str, field(description="修复指令与整改说明（留空自动生成）")] = "",
    deadline_minutes: Annotated[int, field(description="修复工单截止时长（分钟）")] = 60,
    fix_scope: Annotated[str, field(description="修复责任分层（m2_platform / m1_business）")] = "m2_platform",
    affected_modules_csv: Annotated[str, field(description="指定涉及架构模块编号（逗号分隔，留空自动注入当前生效架构基线）")] = "",
) -> str:
    camp = tx.require(AcceptanceCampaign, campaign_id)
    target = tx.require(ReleaseTarget, camp.target_id)
    if deadline_minutes < 1 or deadline_minutes > 1440:
        raise InvariantError("修复工单截止时长必须在 1 到 1440 分钟之间", code="INVALID_DEADLINE")
    clean_scope = str(fix_scope or "m2_platform").strip().lower() or "m2_platform"
    if clean_scope not in ("m2_platform", "m1_business"):
        raise InvariantError("修复责任分层仅允许 m2_platform 或 m1_business", code="INVALID_FIX_SCOPE")

    open_defects = tx.query(DefectTicket, campaign_id=camp.campaign_id, status="OPEN")
    requested = [d.strip() for d in str(defect_ids_csv or "").split(",") if d.strip()]
    if requested:
        by_id = {d.defect_id: d for d in open_defects}
        selected = [by_id[did] for did in requested if did in by_id]
        if len(selected) != len(requested):
            missing = [did for did in requested if did not in by_id]
            raise InvariantError(f"指定缺陷不存在或已关闭：{missing}", code="DEFECT_NOT_OPEN")
    else:
        selected = list(open_defects)

    if not selected:
        raise InvariantError(f"战役 {camp.campaign_id} 当前无可派发的待修复缺陷单", code="NO_OPEN_DEFECTS_TO_FIX")

    req_mod_ids = [m.strip() for m in str(affected_modules_csv or "").split(",") if m.strip()]
    selected_modules: list[ArchitectureModule] = []
    explicit_module_gate = False
    if req_mod_ids:
        for mid in req_mod_ids:
            mod = tx.get(ArchitectureModule, mid)
            if mod is None or mod.status != "ACTIVE":
                raise InvariantError(f"指定架构模块 {mid!r} 不存在或已停用", code="ARCH_MODULE_NOT_ACTIVE")
            selected_modules.append(mod)
        explicit_module_gate = any(bool(m.requires_arch_review) for m in selected_modules)
    else:
        all_active = tx.query(ArchitectureModule, status="ACTIVE")
        if clean_scope == "m2_platform":
            m2_mods = [m for m in all_active if str(m.layer or "").startswith("M2_")]
            selected_modules = m2_mods or list(all_active)
        else:
            m1_mods = [m for m in all_active if str(m.layer or "").startswith("M1_")]
            selected_modules = m1_mods or list(all_active)

    selected_mod_ids = {m.module_id for m in selected_modules}
    active_invariants = [
        inv
        for inv in tx.query(ArchitectureInvariant, status="ACTIVE")
        if inv.module_id in selected_mod_ids
    ]
    doc_sections = list(dict.fromkeys(["docs/architecture.md", *[m.doc_section for m in selected_modules if m.doc_section]]))
    architecture_context = {
        "selection_mode": "explicit_modules" if req_mod_ids else "baseline_reference",
        "required_docs": doc_sections,
        "modules": [
            {
                "module_id": m.module_id,
                "module_name": m.module_name,
                "layer": m.layer,
                "owned_paths": m.owned_paths,
                "forbidden_deps": m.forbidden_deps,
                "line_ceiling": m.line_ceiling,
                "doc_section": m.doc_section,
                "requires_arch_review": bool(m.requires_arch_review),
            }
            for m in selected_modules
        ],
        "invariants": [
            {
                "invariant_id": inv.invariant_id,
                "module_id": inv.module_id,
                "title": inv.title,
                "rule_statement": inv.rule_statement,
                "gate_test_ref": inv.gate_test_ref,
                "severity": inv.severity,
            }
            for inv in active_invariants
        ],
    }

    fid = tx.next_id(RemediationWorkItem, prefix="FIX-")
    defect_ids = [d.defect_id for d in selected]
    eff_summary = (
        str(summary or "").strip()
        or f"修复 {target.project_name}（{camp.campaign_id}）的 {len(selected)} 项实测缺陷：{','.join(defect_ids)}"
    )
    tx.add(
        RemediationWorkItem(
            item_id=fid,
            from_role="ReleaseCoordinator",
            reply_role="ReleaseCoordinator",
            to_target="PlatformFixEngineer",
            operation="execute_m2_remediation",
            summary=eff_summary,
            payload={
                "fix_id": fid,
                "campaign_id": camp.campaign_id,
                "target_id": target.target_id,
                "project_name": target.project_name,
                "commit_sha": target.commit_sha,
                "entry_url": target.entry_url,
                "fix_scope": clean_scope,
                "defect_ids": defect_ids,
                "affected_modules": req_mod_ids,
                "architecture_context": architecture_context,
                "defects": [
                    {
                        "defect_id": d.defect_id,
                        "perspective": d.perspective,
                        "severity": d.severity,
                        "title": d.title,
                        "repro_evidence": d.repro_evidence,
                        "screenshot": d.screenshot.model_dump(mode="json") if d.screenshot is not None else None,
                    }
                    for d in selected
                ],
            },
            deadline_at=tx.now + timedelta(minutes=int(deadline_minutes)),
            campaign_id=camp.campaign_id,
            target_id=target.target_id,
            defect_ids_csv=",".join(defect_ids),
            fix_scope=clean_scope,
            affected_modules_csv=",".join(req_mod_ids),
            arch_review_status="PENDING" if explicit_module_gate else "NOT_REQUIRED",
        )
    )
    return fid


@multi_perspective_qa.role
class ReleaseCoordinator(Role):
    """验收总控调度岗：维护架构治理基线、登记待验收版本、发起五路并发验收、派发底座修复并推进复测收敛。"""

    allowed_actions = (
        "register_release_target",
        "launch_acceptance_round",
        "dispatch_remediation_order",
        "register_architecture_module",
        "register_architecture_invariant",
        "seed_platform_architecture_baseline",
        "ArchitectureModule.deprecate",
        "ReleaseTarget.halt",
        "DefectTicket.mark_verified",
        "WorkItemGroup.cancel",
        "KnowledgeDoc.create_draft",
        "KnowledgeDoc.update_draft",
        "KnowledgeDoc.publish",
        "KnowledgeDoc.supersede",
        "EpisodeCase.create_draft",
    )
    rls_unscoped = True

    @sop(trigger="新版本提测或上一轮被否决退回补洞完成修复后")
    def coordinate_rounds(self) -> str:
        """先核对架构治理基线、版本档案与历史阻断缺陷是否已全部复测关闭；派发底座修复工单时尽量标注涉及的架构模块，完成后待架构复核无阻塞再发起新一轮五路并发验收。"""
        return "核对架构基线与历史缺陷关闭状态、派发修复或发起多视角并发验收"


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
    """独立只读元审计员（盲区质询官）：汇总全视角证据与架构边界复核，签发唯一生效终审裁决。"""

    allowed_actions = (
        "AcceptanceCampaign.sign_off",
        "AcceptanceCampaign.veto_backfill",
        "DefectTicket.waive_non_blocker",
        "register_architecture_module",
        "register_architecture_invariant",
        "ArchitectureModule.deprecate",
        "ArchitectureInvariant.supersede",
        "approve_remediation_architecture",
        "reject_remediation_architecture",
        "KnowledgeDoc.create_draft",
        "KnowledgeDoc.update_draft",
        "KnowledgeDoc.publish",
        "KnowledgeDoc.supersede",
        "EpisodeCase.create_draft",
        "EpisodeCase.publish",
        "EpisodeCase.archive",
    )
    rls_unscoped = True

    @sop(trigger="汇合栅栏全部五路回执收齐并触发终审唤醒时")
    def audit_and_verdict(self) -> str:
        """逐一核对五路回执、交叉审阅所有缺陷单、现场截图与本版本所有已办结修复工单；凡触及核心架构模块或修改/放宽既有测试断言（modified_existing_assertions=true）的修复工单，必须先对照架构红线核验并显式执行核准或驳回架构复核，确认零架构腐化与零阻断缺陷后方可签发 SIGN_OFF。"""
        return "汇总全视角证据、完成修复工单架构复核并签发 SIGN_OFF 或 VETO_BACKFILL"


@multi_perspective_qa.role
class PlatformFixEngineer(Role):
    """M2 平台底座修复工程师：依据架构边界与红线基线完成通用底座根因修复、双端重打包并如实回传架构声明与验证回执。"""

    allowed_actions = (
        "WorkItem.start",
        "WorkItem.release",
        "WorkItem.complete",
        "WorkItem.reject",
        "RemediationWorkItem.start",
        "RemediationWorkItem.release",
        "RemediationWorkItem.complete",
        "RemediationWorkItem.reject",
    )
    rls_unscoped = True

    @sop(trigger="收到底座缺陷修复派单时")
    def fix_and_verify(self) -> str:
        """先认领修复工单，必读派单注入的系统架构边界、生效红线与权威架构文档（docs/architecture.md），严格遵守 M1×M2 隔离与零行业硬编码完成通用根因修复、回归单测与双端重打包；严禁静默修改或放宽既有测试断言/安全白名单，如确需调整必须在回执中如实声明 modified_existing_assertions=true 并附完整依据，触发元审计员架构复核。"""
        return "核阅架构边界与红线后完成通用底座修复并如实提交架构声明回执"

    @objective(goal="零行业硬编码与全门禁通过")
    def m2_purity(self) -> str:
        """严禁在平台底座写死具体行业/实体特判，每次修复都必须附带可复现的回归单测与门禁验证摘要。"""
        return "通用化根因修复且双端回归全绿"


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


@multi_perspective_qa.invariant(code="REMEDIATION_ARCH_REVIEW_REQUIRED_BEFORE_SIGNOFF")
def inv_remediation_arch_review_required_before_signoff(tx: ReadContext) -> None:
    """红线 4：凡触及核心架构模块或修改既有测试断言的修复工单，未经元审计员显式架构核准前严禁签发 SIGN_OFF。"""
    for camp in tx.query(AcceptanceCampaign, status="SIGNED_OFF"):
        for fix in tx.query(RemediationWorkItem, target_id=camp.target_id, status="COMPLETED"):
            if _remediation_requires_arch_review(tx, fix) and fix.arch_review_status != "APPROVED":
                raise InvariantError(
                    f"修复工单 {fix.item_id} 涉及核心架构模块或修改了既有测试断言，尚未通过独立元审计员架构复核（当前状态：{fix.arch_review_status}），严禁签发 SIGN_OFF",
                    code="PENDING_ARCH_REVIEW",
                )
