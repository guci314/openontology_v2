"""企业生产计划、多层 BOM 与质量管理（ERP PP/QM）纯业务领域模型（Pure PIM）。

本模块严守纯领域蓝图边界：零数据库驱动、零网络 IO、零外部系统同步技术字段。
覆盖中国制造业（ISO 9001 / GB/T 19001 与标准成本会计准则）核心制造治理全生命周期：
1. 生产计划与质量治理政策参数（强制质量放行锁定、0.00 成本守恒锁定、GB/T 2828.1 抽样参数、
   独立质检官 48h 改派时限、外部实验室 72h/96h 时限、让步特采分级授权门槛、测量设备校准宽限期、已关账期间）；
2. 物料主档与可用库存池（严格剥离质量冻结库存，严禁超可用非冻结库存预占）、多层无环 BOM 版本控制（DFS 环检测）；
3. MRP 净需求展开、计划订单转生产工单承诺、物料预占与完工自动核销释放；
4. 车间领料投产、工序报工与跨月在制品（WIP）结转、完工强制生成质量检验批（快照锁定抽样方案）；
5. 独立质检官实名收件箱签名判定与利益回避、外部实验室 LIMS 签署报告前置、让步特采分级审批与受限客户校验；
6. 凭放行/已批特采入成品库、拒收报废品物理隔离（严禁回良品库或重新放行）；
7. 工单标准成本 0.00 守恒结算、终态不可逆关单及三方会签红字冲销重开机制；
8. 面向外部客户与监管方的最小可见字段白名单公开批次质量溯源查询台（零成本/BOM/PII 泄露）。
"""

from __future__ import annotations

import hashlib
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

DEFAULT_PLANT_CODE = "华东精密制造一厂"
_ZERO = Decimal("0.00")
_TWO_DP = Decimal("0.01")

_INSPECTOR_CHOICES: tuple[str, ...] = ("organ:inspector_lin", "organ:inspector_xu")
_INSPECTOR_CHOICE_LABELS: dict[str, str] = {
    "organ:inspector_lin": "林致远（独立质检官）",
    "organ:inspector_xu": "徐明哲（独立质检官）",
}
_LAB_SIGNER_CHOICES: tuple[str, ...] = ("organ:lab_song", "organ:lab_he")
_LAB_SIGNER_CHOICE_LABELS: dict[str, str] = {
    "organ:lab_song": "宋知行博士（外部实验室签署人）",
    "organ:lab_he": "何婉清高工（外部实验室签署人）",
}
_ACTOR_CHOICE_LABELS: dict[str, str] = {
    "human:masterdata_zhou": "周明德（主数据管理员）",
    "human:planner_chen": "陈志强（生产计划员）",
    "human:shopfloor_zhao": "赵建军（车间主管）",
    "human:qc_coord_sun": "孙丽华（质量协调员）",
    "human:warehouse_wang": "王海峰（仓库主管）",
    "human:cost_li": "李秀英（成本会计）",
    "human:compliance_wu": "吴雅琴（质量合规复核官）",
    **_INSPECTOR_CHOICE_LABELS,
    **_LAB_SIGNER_CHOICE_LABELS,
}
_ACTOR_SHORT_NAMES: dict[str, str] = {
    "human:masterdata_zhou": "周明德",
    "human:planner_chen": "陈志强",
    "human:shopfloor_zhao": "赵建军",
    "human:qc_coord_sun": "孙丽华",
    "human:warehouse_wang": "王海峰",
    "human:cost_li": "李秀英",
    "human:compliance_wu": "吴雅琴",
    "organ:inspector_lin": "林致远",
    "organ:inspector_xu": "徐明哲",
    "organ:lab_song": "宋知行",
    "organ:lab_he": "何婉清",
}


def _short_actor_name(actor_id: str) -> str:
    aid = (actor_id or "").strip()
    if aid in _ACTOR_SHORT_NAMES:
        return _ACTOR_SHORT_NAMES[aid]
    lbl = _ACTOR_CHOICE_LABELS.get(aid)
    if lbl:
        return lbl.split("（", 1)[0]
    return aid.split(":", 1)[-1] if ":" in aid else aid


def _q2(val: Decimal | str | int | float) -> Decimal:
    return Decimal(str(val)).quantize(_TWO_DP, rounding=ROUND_HALF_UP)


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _validate_period(period: str) -> str:
    p = (period or "").strip()
    if len(p) != 7 or p[4] != "-" or not (p[:4].isdigit() and p[5:].isdigit()):
        raise InvariantError("会计期间格式必须为 YYYY-MM（例如 2026-12）", code="ACCOUNTING_PERIOD_INVALID")
    mm = int(p[5:])
    if mm < 1 or mm > 12:
        raise InvariantError("会计期间月份必须在 01 至 12 之间", code="ACCOUNTING_PERIOD_INVALID")
    return p


def _derive_gbt2828_sampling(lot_qty: Decimal, level: str, aql: Decimal) -> tuple[int, int, int]:
    """按 GB/T 2828.1 规则依据批量、检验水平与 AQL 确定性推导样本量、接收数 Ac 与拒收数 Re。"""
    n_int = max(1, int(lot_qty))
    lvl = level if level in ("I", "II", "III") else "II"
    if n_int <= 15:
        base = {"I": 2, "II": 3, "III": 5}[lvl]
    elif n_int <= 50:
        base = {"I": 3, "II": 8, "III": 13}[lvl]
    elif n_int <= 150:
        base = {"I": 8, "II": 20, "III": 32}[lvl]
    elif n_int <= 500:
        base = {"I": 20, "II": 50, "III": 80}[lvl]
    else:
        base = {"I": 32, "II": 80, "III": 125}[lvl]
    sample_size = min(n_int, base)
    if aql <= Decimal("0.40"):
        ac = 0
    elif aql <= Decimal("0.65"):
        ac = 0 if sample_size < 20 else 1
    elif aql <= Decimal("1.00"):
        ac = 0 if sample_size < 13 else (1 if sample_size < 50 else 2)
    else:
        ac = 1 if sample_size < 32 else (2 if sample_size < 80 else 3)
    return sample_size, ac, ac + 1


def _hash_inspector_cert(inspector_id: str, signature: str) -> str:
    raw = f"{inspector_id.strip()}::{signature.strip()}".encode("utf-8")
    return "CERT-" + hashlib.sha256(raw).hexdigest()[:12].upper()


def _detect_bom_cycle(
    tx: TxContext,
    candidate_bom_id: str,
    candidate_parent_material_id: str,
) -> list[str] | None:
    """在所有已激活 BOM 与当前待激活草稿 BOM 构成的有向图中执行全图多层无环校验。"""
    adj: dict[str, list[str]] = {}
    all_boms = tx.query(PpBomHeader)
    active_bom_ids = {b.id for b in all_boms if b.status == "BOM_ACTIVE"}
    active_bom_ids.add(candidate_bom_id)
    bom_parent = {b.id: b.parent_material_id for b in all_boms}
    bom_parent[candidate_bom_id] = candidate_parent_material_id

    for line in tx.query(PpBomLine):
        if line.bom_id in active_bom_ids:
            parent_mat = bom_parent.get(line.bom_id)
            if parent_mat:
                adj.setdefault(parent_mat, []).append(line.component_material_id)

    visited: dict[str, int] = {}  # 0=unvisited, 1=visiting, 2=done
    path: list[str] = []

    def _dfs(node: str) -> list[str] | None:
        visited[node] = 1
        path.append(node)
        for nxt in adj.get(node, ()):
            if nxt == node:
                return [node, nxt]
            state = visited.get(nxt, 0)
            if state == 1:
                idx = path.index(nxt)
                return path[idx:] + [nxt]
            if state == 0:
                found = _dfs(nxt)
                if found is not None:
                    return found
        path.pop()
        visited[node] = 2
        return None

    for start_node in list(adj.keys()):
        if visited.get(start_node, 0) == 0:
            cycle = _dfs(start_node)
            if cycle is not None:
                return cycle
    return None


def _check_calibration_validity(
    now_dt: datetime,
    calibrated_until: datetime | None,
    grace_days: int,
    grace_reviewer_cert_no: str,
) -> tuple[bool, str, str]:
    """核验测量设备校准有效期与政策宽限期持证复核要求。返回 (ok, code, message)。"""
    if calibrated_until is None:
        return False, "CALIBRATION_MISSING", "缺少测量设备校准有效期记录，严禁放行"
    now_u = _as_utc(now_dt)
    cal_u = _as_utc(calibrated_until)
    if now_u <= cal_u:
        return True, "", ""
    grace_end = cal_u + timedelta(days=int(grace_days))
    if now_u <= grace_end:
        if not (grace_reviewer_cert_no or "").strip():
            return (
                False,
                "CALIBRATION_GRACE_REVIEWER_REQUIRED",
                f"测量设备已超出常规校准期但在政策 {grace_days} 天宽限期内，必须留存持证复核员证书编号方可放行",
            )
        return True, "", ""
    return (
        False,
        "CALIBRATION_EXPIRED",
        f"测量设备已超校准有效期及 {grace_days} 天政策宽限期，严禁放行",
    )


erp_pp_qm = Ontology(
    "erp_pp_qm",
    description="企业生产计划、多层 BOM 与质量管理（ERP PP/QM）",
)


# =====================================================================
# 1. 外部确定性系统接口（由系统接线层绑定，领域层保持纯声明）
# =====================================================================
class PpWmsWarehouseApi(ServiceInterface):
    """WMS 仓储执行接口：承接车间领料出库、成品放行入库与报废品物理隔离。"""

    @op(readonly=False, description="过账车间领料出库")
    def issue_material(
        self,
        issue_id: Annotated[str, field(description="领料单编号")],
        order_id: Annotated[str, field(description="生产工单编号")],
        material_code: Annotated[str, field(description="领用物料编码")],
        qty: Annotated[Decimal, field(description="实领数量")],
        material_cost: Annotated[Decimal, field(description="直接材料成本（元）")],
        idem_key: Annotated[str, field(description="防重流水号")],
    ) -> dict[str, Any]: ...

    @op(readonly=False, description="凭质量放行单过账成品入库")
    def receive_finished_goods(
        self,
        receipt_id: Annotated[str, field(description="成品入库单编号")],
        order_id: Annotated[str, field(description="生产工单编号")],
        lot_id: Annotated[str, field(description="质检批编号")],
        material_code: Annotated[str, field(description="产成品物料编码")],
        batch_no: Annotated[str, field(description="产品批次号")],
        qty: Annotated[Decimal, field(description="入库数量")],
        standard_cost: Annotated[Decimal, field(description="合格成品标准入库成本（元）")],
        receipt_type: Annotated[str, field(description="入库类别（合格放行/让步特采）")],
        restriction_note: Annotated[str, field(description="受限使用说明")],
        idem_key: Annotated[str, field(description="防重流水号")],
    ) -> dict[str, Any]: ...

    @op(readonly=False, description="报废品物理隔离入报废库")
    def quarantine_scrap(
        self,
        scrap_id: Annotated[str, field(description="报废隔离单编号")],
        order_id: Annotated[str, field(description="生产工单编号")],
        lot_id: Annotated[str, field(description="质检批编号")],
        material_code: Annotated[str, field(description="物料编码")],
        batch_no: Annotated[str, field(description="产品批次号")],
        scrap_qty: Annotated[Decimal, field(description="隔离报废数量")],
        scrap_loss: Annotated[Decimal, field(description="废品损失金额（元）")],
        quarantine_zone: Annotated[str, field(description="隔离库位")],
        idem_key: Annotated[str, field(description="防重流水号")],
    ) -> dict[str, Any]: ...


class LimsLabApi(ServiceInterface):
    """外部实验室 LIMS 检测接口：下发检测委托单、幂等追催重发与超期作废。"""

    @op(readonly=False, description="下发或幂等重发实验室检测委托单")
    def submit_lab_order(
        self,
        lab_order_id: Annotated[str, field(description="检测委托单编号")],
        lot_id: Annotated[str, field(description="质检批编号")],
        batch_no: Annotated[str, field(description="产品批次号")],
        material_code: Annotated[str, field(description="物料编码")],
        lab_name: Annotated[str, field(description="检测机构名称")],
        test_items: Annotated[str, field(description="检测项目清单")],
        idem_key: Annotated[str, field(description="防重委托流水号")],
    ) -> dict[str, Any]: ...

    @op(readonly=False, description="超期升级作废原检测委托单")
    def cancel_lab_order(
        self,
        lab_order_id: Annotated[str, field(description="检测委托单编号")],
        lot_id: Annotated[str, field(description="质检批编号")],
        reason: Annotated[str, field(description="作废原因")],
        idem_key: Annotated[str, field(description="防重作废流水号")],
    ) -> dict[str, Any]: ...


class GlPostingApi(ServiceInterface):
    """总账会计过账接口：过账工单 0.00 守恒标准成本结算凭证与红字冲销凭证。"""

    @op(readonly=False, description="过账工单标准成本结算凭证")
    def post_cost_settlement(
        self,
        settlement_id: Annotated[str, field(description="成本结算凭证号")],
        order_id: Annotated[str, field(description="生产工单编号")],
        accounting_period: Annotated[str, field(description="会计期间")],
        material_cost: Annotated[Decimal, field(description="直接材料成本（元）")],
        labor_cost: Annotated[Decimal, field(description="直接人工成本（元）")],
        overhead_cost: Annotated[Decimal, field(description="制造费用（元）")],
        finished_std_cost: Annotated[Decimal, field(description="合格成品标准入库成本（元）")],
        scrap_loss: Annotated[Decimal, field(description="废品损失（元）")],
        total_variance: Annotated[Decimal, field(description="生产差异合计（元）")],
        idem_key: Annotated[str, field(description="防重过账流水号")],
    ) -> dict[str, Any]: ...

    @op(readonly=False, description="过账工单红字冲销凭证")
    def post_red_reversal(
        self,
        reversal_id: Annotated[str, field(description="红字冲销凭证号")],
        orig_settlement_id: Annotated[str, field(description="原蓝字结算凭证号")],
        order_id: Annotated[str, field(description="生产工单编号")],
        accounting_period: Annotated[str, field(description="红字冲销期间")],
        reversal_amount: Annotated[Decimal, field(description="红字全额冲销投入成本总额（元）")],
        reason: Annotated[str, field(description="冲销重开原因")],
        idem_key: Annotated[str, field(description="防重红字流水号")],
    ) -> dict[str, Any]: ...


# =====================================================================
# 2. 外部协作者与人工终端（实名收件箱与零信任对手方）
# =====================================================================
class IndependentInspectorTerminal(AgentInterface):
    """独立质检官终端：接收质量检验批待办并提交电子签名、利益回避声明与数量拆分判定。"""

    @skill()
    def judge_inspection_lot(self, summary: str, detail: dict[str, Any]) -> dict[str, Any]:
        """独立质检官对检验批签署放行、让步特采或拒收报废判定。"""
        ...


class LabSignerTerminal(AgentInterface):
    """外部实验室报告签署终端：由授权签字人签署检测报告回执并回传合格结论。"""

    @skill()
    def sign_lab_report(self, summary: str, detail: dict[str, Any]) -> dict[str, Any]:
        """实验室授权签署人签发正式检测报告回执。"""
        ...


class CustomerQualityPortalAgent(AgentInterface):
    """外部客户与监管质量通告终端：零信任对手方，仅接收批次放行/拒收/召回公开通知。"""

    @skill()
    def notify_quality_event(self, batch_no: str, event_type: str, message: str) -> dict[str, Any]:
        """向外部客户或监管方推送脱敏质量事件通知。"""
        ...


erp_pp_qm.use(PpWmsWarehouseApi)
erp_pp_qm.use(LimsLabApi)
erp_pp_qm.use(GlPostingApi)
erp_pp_qm.use(IndependentInspectorTerminal, trust="organ")
erp_pp_qm.use(LabSignerTerminal, trust="organ")
erp_pp_qm.use(CustomerQualityPortalAgent, trust="counterparty")


# =====================================================================
# 3. 结构化回执与服务执行结果值对象（强类型中文展示标签）
# =====================================================================
class QmInspectionVerdictReceipt(Value):
    """独立质检官签名判定回执。"""

    conflict_free_declared: bool = field(default=True, description="确认与本批生产无利益关联")
    relation_hit: bool = field(default=False, description="是否命中应回避利益关联情形")
    electronic_signature: str = field(default="", description="独立质检官电子签名凭证")
    release_qty: Decimal = field(default=_ZERO, description="合格放行数量")
    concession_qty: Decimal = field(default=_ZERO, description="申请让步特采数量")
    scrap_qty: Decimal = field(default=_ZERO, description="拒收报废数量")
    concession_restriction: str = field(default="", description="让步特采受限条件")
    conclusion: str = field(default="按国标抽检合格，予以放行", description="质检判定结论")


class QmLabSignReceipt(Value):
    """外部实验室报告人工签署回执（强制实名电子签名与检测结论留痕）。"""

    passed: bool = field(default=True, description="检测结果是否合格")
    signer_signature: str = field(description="实验室授权签署人电子签名")
    measurement_summary: str = field(description="检测结论摘要（脱敏）")


class QmExceptionReviewReceipt(Value):
    """质量与内控合规异常处置回执。"""

    approved: bool = field(default=True, description="是否完成合规复核")
    directive: str = field(default="已核查留痕并按制造质量红线闭环处置", description="合规处置意见")


class PolicyCreateResult(Value):
    """创建治理政策执行结果。"""

    policy_id: str = field(description="治理政策编号")
    policy_name: str = field(description="政策名称")
    closed_accounting_period: str = field(description="已关账会计期间")


class PolicyUpdateResult(Value):
    """调整治理政策执行结果。"""

    policy_id: str = field(description="治理政策编号")
    default_aql: str = field(description="默认抽样 AQL")
    calibration_grace_days: int = field(description="设备校准宽限天数")
    closed_accounting_period: str = field(description="已关账会计期间")


class PolicyStatusResult(Value):
    """治理政策状态变更结果。"""

    policy_id: str = field(description="治理政策编号")
    status: str = field(description="政策当前状态")


class MaterialCreateResult(Value):
    """创建物料主档执行结果。"""

    material_id: str = field(description="物料主档编号")
    material_code: str = field(description="物料编码")
    available_qty: str = field(description="可用非冻结库存数量")


class MaterialReplenishResult(Value):
    """物料期初补货执行结果。"""

    material_id: str = field(description="物料主档编号")
    on_hand_qty: str = field(description="现有库存数量")
    available_qty: str = field(description="可用非冻结库存数量")


class MaterialStatusResult(Value):
    """物料主档状态变更结果。"""

    material_id: str = field(description="物料主档编号")
    status: str = field(description="物料当前状态")


class BomCreateResult(Value):
    """创建草稿 BOM 执行结果。"""

    bom_id: str = field(description="BOM 版本编号")
    bom_code: str = field(description="BOM 编码")
    status: str = field(description="BOM 当前状态")


class BomLineAddResult(Value):
    """添加 BOM 子件明细执行结果。"""

    bom_line_id: str = field(description="BOM 明细编号")
    bom_id: str = field(description="BOM 版本编号")
    component_code: str = field(description="子件物料编码")


class BomActivateResult(Value):
    """激活多层 BOM 执行结果。"""

    bom_id: str = field(description="BOM 版本编号")
    bom_code: str = field(description="BOM 编码")
    status: str = field(description="BOM 当前状态")
    line_count: int = field(description="子件明细行数")


class BomStatusResult(Value):
    """BOM 版本状态变更结果。"""

    bom_id: str = field(description="BOM 版本编号")
    status: str = field(description="BOM 当前状态")


class MrpPlanResult(Value):
    """MRP 净需求展开执行结果。"""

    planned_order_id: str = field(description="计划订单编号")
    available_base_qty: str = field(description="MRP 可用库存基数")
    net_requirement_qty: str = field(description="净需求数量")
    status: str = field(description="计划订单状态")


class PlannedOrderStatusResult(Value):
    """计划订单状态变更结果。"""

    planned_order_id: str = field(description="计划订单编号")
    status: str = field(description="计划订单状态")


class ProductionOrderCreateResult(Value):
    """计划订单转生产工单执行结果。"""

    order_id: str = field(description="生产工单编号")
    batch_no: str = field(description="产品批次号")
    planned_qty: str = field(description="计划生产数量")
    status: str = field(description="工单当前状态")


class ProductionOrderReleaseResult(Value):
    """生产工单下达预占执行结果。"""

    order_id: str = field(description="生产工单编号")
    status: str = field(description="工单当前状态")
    reservation_ids: list[str] = field(description="锁定预占凭证列表")


class ExtraReservationResult(Value):
    """追加在制工单物料预占结果。"""

    reservation_id: str = field(description="预占凭证编号")
    order_id: str = field(description="生产工单编号")
    reserved_qty: str = field(description="追加预占数量")


class MaterialIssueResult(Value):
    """车间领料出库执行结果。"""

    issue_id: str = field(description="领料出库单号")
    material_cost: str = field(description="本次直接材料成本（元）")
    order_material_cost: str = field(description="工单累计直接材料（元）")


class OperationReportResult(Value):
    """车间工序报工执行结果。"""

    confirmation_id: str = field(description="工序报工单号")
    order_labor_cost: str = field(description="工单累计直接人工（元）")
    order_overhead_cost: str = field(description="工单累计制造费用（元）")


class WipCarryForwardResult(Value):
    """跨月在制品结转执行结果。"""

    order_id: str = field(description="生产工单编号")
    wip_carried_amount: str = field(description="跨月结转在制品金额（元）")
    accounting_period: str = field(description="结转后会计期间")


class ProductionCompleteResult(Value):
    """工单完工报检执行结果。"""

    order_id: str = field(description="生产工单编号")
    lot_id: str = field(description="质量检验批编号")
    locked_aql: str = field(description="快照锁定 AQL")
    locked_sample_size: int = field(description="快照锁定样本量")
    locked_ac: int = field(description="快照锁定接收数 Ac")
    locked_re: int = field(description="快照锁定拒收数 Re")
    lab_report_status: str = field(description="外部实验室复检状态")
    status: str = field(description="工单当前状态")


class OrderStatusResult(Value):
    """生产工单状态变更结果。"""

    order_id: str = field(description="生产工单编号")
    status: str = field(description="工单当前状态")


class InspectionDispatchResult(Value):
    """派发检验批至独立质检官执行结果。"""

    lot_id: str = field(description="质量检验批编号")
    work_item_id: str = field(description="质检判定待办编号")
    assigned_inspector_id: str = field(description="指派独立质检官")
    status: str = field(description="检验批当前状态")


class InspectorReassignResult(Value):
    """独立质检官超期改派执行结果。"""

    lot_id: str = field(description="质量检验批编号")
    new_work_item_id: str = field(description="新派发待办编号")
    assigned_inspector_id: str = field(description="改派独立质检官")


class LabOrderCreateResult(Value):
    """下发外部实验室检测委托结果。"""

    lab_order_id: str = field(description="实验室委托单编号")
    work_item_id: str = field(description="实验室签署待办编号")
    status: str = field(description="委托单当前状态")


class LabOrderResendResult(Value):
    """外部实验室委托单幂等追催结果。"""

    lab_order_id: str = field(description="实验室委托单编号")
    resend_count: int = field(description="累计幂等追催次数")


class LabOrderEscalateResult(Value):
    """外部实验室超期升级作废结果。"""

    lab_order_id: str = field(description="实验室委托单编号")
    status: str = field(description="委托单当前状态")
    alert_work_item_id: str = field(description="合规预警待办编号")


class LabReceiptApplyResult(Value):
    """核销外部实验室报告回执执行结果。"""

    lab_order_id: str = field(description="实验室委托单编号")
    lot_id: str = field(description="质量检验批编号")
    status: str = field(description="委托单当前状态")
    lab_report_status: str = field(description="外部实验室复检状态")
    lab_report_signed: bool = field(description="实验室合格报告已回传")


class InspectionVerdictResult(Value):
    """核销独立质检官判定回执执行结果。"""

    lot_id: str = field(description="质量检验批编号")
    batch_no: str = field(description="产品批次号")
    status: str = field(description="检验批判定状态")
    release_qty: str = field(description="合格放行数量")
    concession_qty: str = field(description="申请让步特采数量")
    scrap_qty: str = field(description="拒收报废数量")
    order_status: str = field(description="关联生产工单状态")


class InspectionDisputeResult(Value):
    """独立质检判定争议冻结结果。"""

    lot_id: str = field(description="质量检验批编号")
    batch_no: str = field(description="产品批次号")
    status: str = field(description="检验批当前状态")
    dispute_reason: str = field(description="争议冻结原因")
    alert_work_item_id: str = field(description="合规预警待办编号")


class DisputedLotResolveResult(Value):
    """争议检验批解冻改派重检结果。"""

    lot_id: str = field(description="质量检验批编号")
    work_item_id: str = field(description="重检待办编号")
    assigned_inspector_id: str = field(description="改派独立质检官")
    status: str = field(description="检验批当前状态")


class ConcessionCreateResult(Value):
    """发起让步特采分级授权单结果。"""

    concession_id: str = field(description="让步特采单编号")
    total_impact_amount: str = field(description="合计影响金额（元）")
    required_tier: str = field(description="法定分级授权档位")
    status: str = field(description="特采审批状态")


class ConcessionCostSignResult(Value):
    """二级特采成本会计联签结果。"""

    concession_id: str = field(description="让步特采单编号")
    cost_approved_by: str = field(description="成本会计联签人")


class ConcessionPlannerSignResult(Value):
    """二级特采生产计划联签结果。"""

    concession_id: str = field(description="让步特采单编号")
    planner_approved_by: str = field(description="生产计划联签人")


class ConcessionApproveResult(Value):
    """质量合规终批让步特采结果。"""

    concession_id: str = field(description="让步特采单编号")
    status: str = field(description="特采审批状态")
    lot_status: str = field(description="关联检验批状态")
    order_status: str = field(description="关联生产工单状态")


class ConcessionRejectResult(Value):
    """驳回让步特采申请结果。"""

    concession_id: str = field(description="让步特采单编号")
    status: str = field(description="特采审批状态")
    lot_status: str = field(description="关联检验批状态")
    alert_work_item_id: str = field(description="合规预警待办编号")


class GoodsReceiptResult(Value):
    """成品放行与特采入库执行结果。"""

    receipt_id: str = field(description="成品入库单号")
    received_qty: str = field(description="本次实收入库数量")
    standard_cost_amount: str = field(description="合格成品标准入库成本（元）")


class ScrapQuarantineResult(Value):
    """拒收报废品物理隔离执行结果。"""

    scrap_id: str = field(description="报废隔离单号")
    scrap_qty: str = field(description="本次隔离报废数量")
    scrap_loss_amount: str = field(description="核算废品损失金额（元）")


class CostSettlementResult(Value):
    """生产工单标准成本 0.00 守恒结算结果。"""

    settlement_id: str = field(description="成本结算凭证号")
    order_id: str = field(description="生产工单编号")
    total_input_cost: str = field(description="总投入成本（元）")
    finished_standard_cost: str = field(description="合格成品标准入库成本（元）")
    scrap_loss_cost: str = field(description="废品损失成本（元）")
    total_variance: str = field(description="生产差异合计（元）")
    released_reservation_qty: str = field(description="自动释放预占数量")
    status: str = field(description="工单当前状态")


class OrderReopenRequestResult(Value):
    """已结算工单三方会签重开申请结果。"""

    order_id: str = field(description="生产工单编号")
    status: str = field(description="工单当前状态")
    alert_work_item_id: str = field(description="合规预警待办编号")


class OrderReopenCountersignResult(Value):
    """工单重开三方会签确认结果。"""

    order_id: str = field(description="生产工单编号")
    shopfloor_signed: bool = field(description="车间主管已会签")
    planner_signed: bool = field(description="生产计划员已会签")
    cost_signed: bool = field(description="成本会计已会签")


class RedReversalResult(Value):
    """红字冲销并重开工单执行结果。"""

    reversal_id: str = field(description="红字冲销凭证号")
    orig_settlement_id: str = field(description="原蓝字结算凭证号")
    reversal_amount: str = field(description="红字全额冲销金额（元）")
    order_status: str = field(description="关联生产工单状态")


class ComplianceAlertCloseResult(Value):
    """办结合规异常预警待办结果。"""

    item_id: str = field(description="合规预警待办编号")
    status: str = field(description="待办当前状态")


# =====================================================================
# 4. 核心业务对象（主档 / 单据 / 守恒台账 / 协作待办）
# =====================================================================
@erp_pp_qm.entity(kind="master")
class PpPolicy(Entity):
    """生产计划与质量治理政策参数：锁定质量放行与成本 0.00 守恒红线及抽样/特采/时限门槛。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="PPOL-", description="政策编号")
    policy_name: str = field(default="制造业 ISO 9001 与标准成本治理政策", description="政策名称")
    mandatory_quality_release: bool = field(default=True, description="强制质量放行不可绕过锁定")
    strict_cost_conservation: bool = field(default=True, description="工单标准成本 0.00 守恒锁定")
    default_aql: Decimal = field(default=Decimal("0.65"), description="默认抽样 AQL（最高 1.50）")
    default_inspection_level: str = field(
        default="II",
        choices=("I", "II", "III"),
        choice_labels={"I": "一般检验水平 I", "II": "一般检验水平 II", "III": "一般检验水平 III"},
        description="默认 GB/T 2828.1 检验水平",
    )
    inspector_sla_hours: int = field(default=48, description="独立质检官超时改派时限（小时）")
    lab_reminding_hours: int = field(default=72, description="外部实验室追催重发时限（小时）")
    lab_escalation_hours: int = field(default=96, description="外部实验室超期升级作废时限（小时）")
    concession_tier1_limit: Decimal = field(default=Decimal("5000.00"), description="让步特采一级授权上限（元）")
    concession_tier2_limit: Decimal = field(default=Decimal("50000.00"), description="让步特采二级联签上限（元）")
    calibration_grace_days: int = field(default=30, description="测量设备校准宽限期天数（最高 30 天）")
    closed_accounting_period: str = field(default="2026-01", description="已关账会计期间（YYYY-MM）")
    effective_from: datetime | None = field(default=None, nullable=True, description="生效时间")
    effective_to: datetime | None = field(default=None, nullable=True, description="废止时间")
    status: str = field(
        default="POLICY_ACTIVE",
        choices=("POLICY_ACTIVE", "POLICY_RETIRED"),
        choice_labels={"POLICY_ACTIVE": "生效中", "POLICY_RETIRED": "已废止"},
        description="政策状态",
    )
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "POLICY_ACTIVE": ("POLICY_RETIRED",),
        "POLICY_RETIRED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {"POLICY_ACTIVE": "生效中", "POLICY_RETIRED": "已废止"}


@erp_pp_qm.entity(kind="master")
class PpMaterialSpec(Entity):
    """物料主档与可用库存池：独立核算现有量、已预占量与质量冻结量，严禁超可用非冻结库存预占。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="MAT-", description="物料主档编号")
    material_code: str = field(index=True, description="物料编码")
    material_name: str = field(description="物料名称")
    material_type: str = field(
        default="MAT_RAW",
        choices=("MAT_RAW", "MAT_SEMI", "MAT_FINISHED"),
        choice_labels={"MAT_RAW": "原材料", "MAT_SEMI": "半成品", "MAT_FINISHED": "产成品"},
        description="物料类别",
    )
    uom: str = field(default="件", description="计量单位")
    standard_unit_cost: Decimal = field(default=_ZERO, description="标准单位成本（元）")
    on_hand_qty: Decimal = field(default=_ZERO, description="现有库存数量")
    reserved_qty: Decimal = field(default=_ZERO, description="已预占数量")
    quality_blocked_qty: Decimal = field(default=_ZERO, description="质量冻结数量（永久脱离 MRP 可用量）")
    safety_stock_qty: Decimal = field(default=_ZERO, description="安全库存数量")
    status: str = field(
        default="MAT_ACTIVE",
        choices=("MAT_ACTIVE", "MAT_OBSOLETE"),
        choice_labels={"MAT_ACTIVE": "启用中", "MAT_OBSOLETE": "已停用"},
        description="物料状态",
    )
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "MAT_ACTIVE": ("MAT_OBSOLETE",),
        "MAT_OBSOLETE": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {"MAT_ACTIVE": "启用中", "MAT_OBSOLETE": "已停用"}


@erp_pp_qm.entity(kind="master")
class PpBomHeader(Entity):
    """多层 BOM 版本主档：工厂行级隔离保护配方机密，激活前强制执行多层无环校验。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="BOM-", description="BOM 版本编号")
    bom_code: str = field(index=True, description="BOM 编码")
    bom_name: str = field(default="标准多层 BOM", description="BOM 名称")
    parent_material_id: Ref[PpMaterialSpec] = field(index=True, description="父项产成品或半成品物料")
    version: str = field(default="V1.0", description="BOM 版本号")
    plant_code: str = field(default=DEFAULT_PLANT_CODE, rls_tag=True, description="所属工厂")
    base_qty: Decimal = field(default=Decimal("1.00"), description="基准产出数量")
    std_labor_cost_per_unit: Decimal = field(default=_ZERO, description="单位标准直接人工成本（元）")
    std_overhead_cost_per_unit: Decimal = field(default=_ZERO, description="单位标准制造费用（元）")
    effective_from: datetime | None = field(default=None, nullable=True, description="生效时间")
    effective_to: datetime | None = field(default=None, nullable=True, description="失效时间")
    status: str = field(
        default="BOM_DRAFT",
        choices=("BOM_DRAFT", "BOM_ACTIVE", "BOM_OBSOLETE"),
        choice_labels={"BOM_DRAFT": "草稿", "BOM_ACTIVE": "已激活", "BOM_OBSOLETE": "已停用"},
        description="版本状态",
    )
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "BOM_DRAFT": ("BOM_ACTIVE", "BOM_OBSOLETE"),
        "BOM_ACTIVE": ("BOM_OBSOLETE",),
        "BOM_OBSOLETE": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {"BOM_DRAFT": "草稿", "BOM_ACTIVE": "已激活", "BOM_OBSOLETE": "已停用"}


@erp_pp_qm.entity(kind="document")
class PpBomLine(Entity):
    """多层 BOM 子件用量明细：记录父子物料层级消耗与标准损耗率。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="BOML-", description="BOM 明细编号")
    bom_id: Ref[PpBomHeader] = field(index=True, description="所属 BOM 版本")
    component_material_id: Ref[PpMaterialSpec] = field(index=True, description="子件物料")
    qty_per_base: Decimal = field(default=Decimal("1.00"), description="每基准产出的标准子件用量")
    scrap_rate: Decimal = field(default=_ZERO, description="标准工艺损耗率（0 至 0.50）")
    is_critical_component: bool = field(default=False, description="是否关键安全件")


@erp_pp_qm.entity(kind="document")
class PpPlannedOrder(Entity):
    """MRP 净需求展开计划订单：基于现有量减预占量减质量冻结量推导净需求。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="PLO-", description="计划订单编号")
    plan_title: str = field(default="", description="计划订单摘要")
    plan_status_label: str = field(default="已排产", description="计划状态说明")
    material_id: Ref[PpMaterialSpec] = field(index=True, description="计划产成品物料")
    bom_id: Ref[PpBomHeader] = field(index=True, description="展开依据的激活 BOM")
    policy_id: Ref[PpPolicy] = field(index=True, description="适用生产质量政策")
    demand_source: str = field(description="独立需求来源（销售订单号或预测编号）")
    gross_requirement_qty: Decimal = field(default=_ZERO, description="毛需求数量")
    available_base_qty: Decimal = field(default=_ZERO, description="MRP 可用库存基数")
    net_requirement_qty: Decimal = field(default=_ZERO, description="净需求数量")
    planned_qty: Decimal = field(default=_ZERO, description="计划排产数量")
    status: str = field(
        default="PLO_PLANNED",
        choices=("PLO_PLANNED", "PLO_CONVERTED", "PLO_CANCELLED"),
        choice_labels={"PLO_PLANNED": "已排产", "PLO_CONVERTED": "已转工单", "PLO_CANCELLED": "已取消"},
        description="计划状态",
    )
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "PLO_PLANNED": ("PLO_CONVERTED", "PLO_CANCELLED"),
        "PLO_CONVERTED": (),
        "PLO_CANCELLED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "PLO_PLANNED": "已排产",
        "PLO_CONVERTED": "已转工单",
        "PLO_CANCELLED": "已取消",
    }


@erp_pp_qm.entity(kind="document")
class PpProductionOrder(Entity):
    """生产工单主单：承载从下达预占、领料报工、跨月 WIP、质检放行、0.00 成本结算到不可逆关单的全生命周期。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="MO-", description="生产工单编号")
    order_title: str = field(default="", description="工单批次摘要")
    order_status_label: str = field(default="已创建", description="工单状态说明")
    planned_order_id: Ref[PpPlannedOrder] = field(index=True, description="来源计划订单")
    material_id: Ref[PpMaterialSpec] = field(index=True, description="产成品物料")
    bom_id: Ref[PpBomHeader] = field(index=True, description="生产依据 BOM")
    policy_id: Ref[PpPolicy] = field(index=True, description="适用治理政策")
    batch_no: str = field(index=True, description="生产批次号")
    planned_qty: Decimal = field(default=_ZERO, description="计划生产数量")
    completed_qty: Decimal = field(default=_ZERO, description="累计完工报工数量")
    received_good_qty: Decimal = field(default=_ZERO, description="已入良品库数量")
    scrapped_qty: Decimal = field(default=_ZERO, description="已隔离报废数量")
    issued_material_cost: Decimal = field(default=_ZERO, description="累计领料直接材料成本（元）")
    reported_labor_cost: Decimal = field(default=_ZERO, description="累计报工直接人工成本（元）")
    reported_overhead_cost: Decimal = field(default=_ZERO, description="累计分摊制造费用（元）")
    wip_carried_amount: Decimal = field(default=_ZERO, description="跨月结转在制品金额（元）")
    accounting_period: str = field(default="2026-12", description="当前归属会计期间")
    reopen_signed_shopfloor: bool = field(default=False, description="重开三方会签-车间主管")
    reopen_signed_planner: bool = field(default=False, description="重开三方会签-生产计划员")
    reopen_signed_cost: bool = field(default=False, description="重开三方会签-成本会计")
    reopen_reason: str = field(default="", description="工单重开事由说明")
    status: str = field(
        default="MO_CREATED",
        choices=(
            "MO_CREATED",
            "MO_RELEASED",
            "MO_IN_PRODUCTION",
            "MO_PENDING_INSPECTION",
            "MO_INSPECTED",
            "MO_SETTLED",
            "MO_REOPEN_PENDING",
            "MO_CLOSED",
        ),
        choice_labels={
            "MO_CREATED": "已创建",
            "MO_RELEASED": "已下达预占",
            "MO_IN_PRODUCTION": "车间生产中",
            "MO_PENDING_INSPECTION": "已完工待检",
            "MO_INSPECTED": "质检已判定",
            "MO_SETTLED": "已成本结算",
            "MO_REOPEN_PENDING": "重开会签中",
            "MO_CLOSED": "已归档关单",
        },
        description="工单状态",
    )
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "MO_CREATED": ("MO_RELEASED",),
        "MO_RELEASED": ("MO_IN_PRODUCTION",),
        "MO_IN_PRODUCTION": ("MO_PENDING_INSPECTION", "MO_INSPECTED"),
        "MO_PENDING_INSPECTION": ("MO_INSPECTED",),
        "MO_INSPECTED": ("MO_SETTLED",),
        "MO_SETTLED": ("MO_CLOSED", "MO_REOPEN_PENDING"),
        "MO_REOPEN_PENDING": ("MO_IN_PRODUCTION",),
        "MO_CLOSED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "MO_CREATED": "已创建",
        "MO_RELEASED": "已下达预占",
        "MO_IN_PRODUCTION": "车间生产中",
        "MO_PENDING_INSPECTION": "已完工待检",
        "MO_INSPECTED": "质检已判定",
        "MO_SETTLED": "已成本结算",
        "MO_REOPEN_PENDING": "重开会签中",
        "MO_CLOSED": "已归档关单",
    }


@erp_pp_qm.entity(kind="ledger")
class PpReservation(Entity):
    """物料预占与自动核销释放台账：绑定唯一生产工单，结算时以实领核销并自动释放差额。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="RSV-", description="预占凭证号")
    summary_title: str = field(default="生产物料预占", description="预占物料摘要")
    order_id: Ref[PpProductionOrder] = field(index=True, description="绑定生产工单")
    material_id: Ref[PpMaterialSpec] = field(index=True, description="预占子件物料")
    reserved_qty: Decimal = field(default=_ZERO, description="预占数量")
    consumed_qty: Decimal = field(default=_ZERO, description="领料实际核销数量")
    released_qty: Decimal = field(default=_ZERO, description="结算自动释放数量")
    status: str = field(
        default="RSV_ACTIVE",
        choices=("RSV_ACTIVE", "RSV_CLEARED"),
        choice_labels={"RSV_ACTIVE": "有效预占", "RSV_CLEARED": "已核销释放"},
        description="预占状态",
    )
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "RSV_ACTIVE": ("RSV_CLEARED",),
        "RSV_CLEARED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {"RSV_ACTIVE": "有效预占", "RSV_CLEARED": "已核销释放"}


@erp_pp_qm.entity(kind="ledger")
class PpMaterialIssue(Entity):
    """车间领料出库台账：工厂行级隔离，核销预占并归集直接材料成本。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="MI-", description="领料单编号")
    order_id: Ref[PpProductionOrder] = field(index=True, description="所属生产工单")
    reservation_id: Ref[PpReservation] = field(index=True, description="核销预占凭证")
    material_id: Ref[PpMaterialSpec] = field(index=True, description="领用物料")
    plant_code: str = field(default=DEFAULT_PLANT_CODE, rls_tag=True, description="所属工厂")
    issued_qty: Decimal = field(default=_ZERO, description="实领数量")
    unit_cost: Decimal = field(default=_ZERO, description="领用标准单位成本（元）")
    material_cost: Decimal = field(default=_ZERO, description="本次领料直接材料成本（元）")
    issued_at: datetime | None = field(default=None, nullable=True, description="领料过账时间")


@erp_pp_qm.entity(kind="ledger")
class PpOperationConfirmation(Entity):
    """车间工序报工台账：工厂行级隔离，按未关账会计期间归集人工与制造费用。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="OPR-", description="工序报工单编号")
    order_id: Ref[PpProductionOrder] = field(index=True, description="所属生产工单")
    plant_code: str = field(default=DEFAULT_PLANT_CODE, rls_tag=True, description="所属工厂")
    operation_seq: int = field(default=10, description="工序号")
    work_center: str = field(default="总装加工中心", description="工作中心")
    reported_qty: Decimal = field(default=_ZERO, description="本次报工产出数量")
    labor_hours: Decimal = field(default=_ZERO, description="实耗人工工时（小时）")
    labor_cost: Decimal = field(default=_ZERO, description="归集直接人工成本（元）")
    overhead_cost: Decimal = field(default=_ZERO, description="分摊制造费用（元）")
    accounting_period: str = field(default="2026-12", description="报工会计期间")
    confirmed_at: datetime | None = field(default=None, nullable=True, description="报工时间")


@erp_pp_qm.entity(kind="document")
class QmInspectionLot(Entity):
    """强制质量检验批：创建时快照锁定 GB/T 2828.1 抽样方案，拒收终态不可重置，脱敏存储质检官个人隐私信息。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="QLOT-", description="检验批编号")
    lot_title: str = field(default="", description="检验批批次摘要")
    lot_status_label: str = field(default="待派发检验", description="当前质量放行状态")
    order_id: Ref[PpProductionOrder] = field(index=True, description="来源生产工单")
    material_id: Ref[PpMaterialSpec] = field(index=True, description="受检产成品物料")
    policy_id: Ref[PpPolicy] = field(index=True, description="创建时锁定政策")
    batch_no: str = field(index=True, description="产品批次号")
    lot_qty: Decimal = field(default=_ZERO, description="报检批量")
    locked_aql: Decimal = field(default=Decimal("0.65"), description="快照锁定 AQL")
    locked_inspection_level: str = field(default="II", description="快照锁定检验水平")
    locked_sample_size: int = field(default=1, description="快照锁定样本量")
    locked_ac: int = field(default=0, description="快照锁定接收数 Ac")
    locked_re: int = field(default=1, description="快照锁定拒收数 Re")
    device_code: str = field(default="CMM-01", description="测量设备编号")
    device_calibrated_until: datetime | None = field(default=None, nullable=True, description="设备校准有效期至")
    grace_reviewer_cert_no: str = field(default="", description="校准宽限期持证复核员证书号")
    requires_lab_report: bool = field(default=False, description="是否必须外部实验室复检")
    lab_report_status: str = field(
        default="LOT_LAB_EXEMPT",
        choices=("LOT_LAB_EXEMPT", "LOT_LAB_PENDING", "LOT_LAB_PASSED", "LOT_LAB_FAILED"),
        choice_labels={
            "LOT_LAB_EXEMPT": "不适用（免检）",
            "LOT_LAB_PENDING": "待外部实验室签署",
            "LOT_LAB_PASSED": "已签署合格回传",
            "LOT_LAB_FAILED": "外部实验室检测不合格",
        },
        description="外部实验室签署报告回传状态",
    )
    lab_report_signed: bool = field(default=False, description="外部实验室合格报告是否已实签回传")
    assigned_inspector_id: str = field(
        default="",
        choice_labels=_ACTOR_CHOICE_LABELS,
        description="当前指派独立质检官",
    )
    dispatched_at: datetime | None = field(default=None, nullable=True, description="检验批派发时间")
    release_qty: Decimal = field(default=_ZERO, description="合格放行数量")
    concession_qty: Decimal = field(default=_ZERO, description="让步特采数量")
    scrap_qty: Decimal = field(default=_ZERO, description="拒收报废数量")
    concession_approved: bool = field(default=False, description="让步特采分级审批是否已通过")
    concession_restriction: str = field(default="", description="让步特采受限条件")
    inspector_signature: str = field(default="", description="独立质检官电子签名凭证")
    inspector_cert_hash: str = field(default="", description="质检官资质脱敏哈希码")
    inspector_pii_vault: str | None = field(
        default=None,
        nullable=True,
        masked=True,
        description="质检官实名隐私核验密文（强制脱敏防侧信道）",
    )
    conflict_free_declared: bool = field(default=False, description="是否已签署无利益关联声明")
    conclusion: str = field(default="", description="质检判定结论摘要")
    received_into_stock_qty: Decimal = field(default=_ZERO, description="已凭本批办理成品入库数量")
    quarantined_scrap_qty: Decimal = field(default=_ZERO, description="已隔离报废数量")
    status: str = field(
        default="LOT_PENDING",
        choices=(
            "LOT_PENDING",
            "LOT_IN_INSPECTION",
            "LOT_RELEASED",
            "LOT_CONCESSION_PENDING",
            "LOT_PARTIAL_RELEASED",
            "LOT_REJECTED",
            "LOT_DISPUTED",
        ),
        choice_labels={
            "LOT_PENDING": "待派发检验",
            "LOT_IN_INSPECTION": "独立检验中",
            "LOT_RELEASED": "全批合格放行",
            "LOT_CONCESSION_PENDING": "特采分级审批中",
            "LOT_PARTIAL_RELEASED": "拆分放行生效",
            "LOT_REJECTED": "全批拒收报废",
            "LOT_DISPUTED": "争议冻结待改派",
        },
        description="检验批状态",
    )
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "LOT_PENDING": ("LOT_IN_INSPECTION",),
        "LOT_IN_INSPECTION": (
            "LOT_RELEASED",
            "LOT_CONCESSION_PENDING",
            "LOT_PARTIAL_RELEASED",
            "LOT_REJECTED",
            "LOT_DISPUTED",
        ),
        "LOT_CONCESSION_PENDING": ("LOT_PARTIAL_RELEASED", "LOT_REJECTED"),
        "LOT_RELEASED": (),
        "LOT_PARTIAL_RELEASED": (),
        "LOT_REJECTED": (),
        "LOT_DISPUTED": ("LOT_IN_INSPECTION",),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "LOT_PENDING": "待派发检验",
        "LOT_IN_INSPECTION": "独立检验中",
        "LOT_RELEASED": "全批合格放行",
        "LOT_CONCESSION_PENDING": "特采分级审批中",
        "LOT_PARTIAL_RELEASED": "拆分放行生效",
        "LOT_REJECTED": "全批拒收报废",
        "LOT_DISPUTED": "争议冻结待改派",
    }


@erp_pp_qm.entity(kind="document")
class QmLabOrder(Entity):
    """外部实验室 LIMS 检测委托单：72h 幂等追催、96h 升级作废改派，无签署件不得作为放行依据。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="LAB-", description="实验室委托单编号")
    lot_batch_label: str = field(default="", description="关联检验批与批次")
    lab_status_label: str = field(default="检测中待签署", description="委托单状态说明")
    lot_id: Ref[QmInspectionLot] = field(index=True, description="关联质检批")
    lab_name: str = field(description="外部检测实验室名称")
    test_items: str = field(description="委托检测项目清单")
    assigned_signer_id: str = field(
        default="",
        choice_labels=_ACTOR_CHOICE_LABELS,
        description="指派实验室签署人",
    )
    resend_count: int = field(default=0, description="幂等重发追催次数")
    dispatched_at: datetime | None = field(default=None, nullable=True, description="委托下发时间")
    signed_by: str = field(default="", description="实验室授权签署人电子签名")
    measurement_summary: str = field(default="", description="检测结论摘要（脱敏）")
    status: str = field(
        default="LAB_DISPATCHED",
        choices=("LAB_DISPATCHED", "LAB_SIGNED_PASSED", "LAB_SIGNED_FAILED", "LAB_CANCELLED"),
        choice_labels={
            "LAB_DISPATCHED": "检测中待签署",
            "LAB_SIGNED_PASSED": "已签署合格",
            "LAB_SIGNED_FAILED": "已签署不合格",
            "LAB_CANCELLED": "已超期作废",
        },
        description="委托单状态",
    )
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "LAB_DISPATCHED": ("LAB_SIGNED_PASSED", "LAB_SIGNED_FAILED", "LAB_CANCELLED"),
        "LAB_SIGNED_PASSED": (),
        "LAB_SIGNED_FAILED": (),
        "LAB_CANCELLED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "LAB_DISPATCHED": "检测中待签署",
        "LAB_SIGNED_PASSED": "已签署合格",
        "LAB_SIGNED_FAILED": "已签署不合格",
        "LAB_CANCELLED": "已超期作废",
    }


@erp_pp_qm.entity(kind="document")
class QmConcessionRequest(Entity):
    """让步特采分级授权单：按总影响金额与特性等级分级联签，严格约束受限客户与用途。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="CNC-", description="让步特采单编号")
    concession_title: str = field(default="", description="特采批次摘要")
    concession_status_label: str = field(default="待分级审批", description="特采状态说明")
    lot_id: Ref[QmInspectionLot] = field(index=True, description="关联检验批")
    order_id: Ref[PpProductionOrder] = field(index=True, description="关联生产工单")
    concession_qty: Decimal = field(default=_ZERO, description="申请特采数量")
    batch_std_cost: Decimal = field(default=_ZERO, description="批次标准成本（元）")
    rework_sorting_cost: Decimal = field(default=_ZERO, description="返工与挑选工时成本（元）")
    downgrade_loss: Decimal = field(default=_ZERO, description="降级与折价损失（元）")
    total_impact_amount: Decimal = field(default=_ZERO, description="合计影响金额（元）")
    characteristic_class: str = field(
        default="CHAR_GENERAL",
        choices=("CHAR_GENERAL", "CHAR_SC", "CHAR_CC"),
        choice_labels={"CHAR_GENERAL": "一般特性", "CHAR_SC": "重要特性（SC）", "CHAR_CC": "关键特性（CC）"},
        description="质量特性等级",
    )
    required_tier: str = field(
        default="TIER1_QA",
        choices=("TIER1_QA", "TIER2_JOINT", "TIER3_EXTERNAL"),
        choice_labels={
            "TIER1_QA": "一级授权（质量合规单批）",
            "TIER2_JOINT": "二级授权（质量+成本+计划三方联签）",
            "TIER3_EXTERNAL": "三级授权（客户/监管书面许可+独立质检官复签）",
        },
        description="法定分级授权档位",
    )
    restriction_customer: str = field(description="限定允许发货客户名称")
    restriction_scope: str = field(description="限定用途与有效期说明")
    qa_approved_by: str = field(default="", choice_labels=_ACTOR_CHOICE_LABELS, description="质量合规审批人")
    cost_approved_by: str = field(default="", choice_labels=_ACTOR_CHOICE_LABELS, description="成本会计联签人")
    planner_approved_by: str = field(default="", choice_labels=_ACTOR_CHOICE_LABELS, description="生产计划联签人")
    customer_permit_no: str = field(default="", description="客户或监管书面让步许可号")
    inspector_countersign: str = field(default="", description="独立质检官复签凭证")
    status: str = field(
        default="CNC_PENDING",
        choices=("CNC_PENDING", "CNC_APPROVED", "CNC_REJECTED"),
        choice_labels={"CNC_PENDING": "待分级审批", "CNC_APPROVED": "已批准特采", "CNC_REJECTED": "已驳回转报废"},
        description="审批状态",
    )
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "CNC_PENDING": ("CNC_APPROVED", "CNC_REJECTED"),
        "CNC_APPROVED": (),
        "CNC_REJECTED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "CNC_PENDING": "待分级审批",
        "CNC_APPROVED": "已批准特采",
        "CNC_REJECTED": "已驳回转报废",
    }


@erp_pp_qm.entity(kind="ledger")
class PpGoodsReceipt(Entity):
    """成品放行入库凭证台账：仅凭独立质检官有效放行或已批准特采单入库，严禁未放行或超量入库。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="FGR-", description="成品入库单号")
    order_id: Ref[PpProductionOrder] = field(index=True, description="所属生产工单")
    lot_id: Ref[QmInspectionLot] = field(index=True, description="依据质量检验批")
    material_id: Ref[PpMaterialSpec] = field(index=True, description="入库产成品物料")
    batch_no: str = field(index=True, description="产品批次号")
    receipt_type: str = field(
        default="RECEIPT_RELEASED",
        choices=("RECEIPT_RELEASED", "RECEIPT_CONCESSION"),
        choice_labels={"RECEIPT_RELEASED": "合格放行入库", "RECEIPT_CONCESSION": "让步特采受限入库"},
        description="入库类型",
    )
    received_qty: Decimal = field(default=_ZERO, description="实收入库数量")
    standard_cost_amount: Decimal = field(default=_ZERO, description="合格成品标准入库成本（元）")
    target_customer: str = field(default="", description="限定收货客户名称（特采入库强制核验）")
    restriction_note: str = field(default="", description="受限使用标识")
    posted_at: datetime | None = field(default=None, nullable=True, description="入库过账时间")


@erp_pp_qm.entity(kind="ledger")
class PpScrapLoss(Entity):
    """拒收报废品物理隔离与废品损失台账：报废品强制入隔离库并计入废品损失，严禁回良品库。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="SCR-", description="报废隔离单号")
    order_id: Ref[PpProductionOrder] = field(index=True, description="所属生产工单")
    lot_id: Ref[QmInspectionLot] = field(index=True, description="依据质量检验批")
    material_id: Ref[PpMaterialSpec] = field(index=True, description="报废物料")
    batch_no: str = field(index=True, description="产品批次号")
    scrap_qty: Decimal = field(default=_ZERO, description="隔离报废数量")
    scrap_loss_amount: Decimal = field(default=_ZERO, description="废品损失金额（元）")
    quarantine_zone: str = field(default="报废物理隔离区-Q01", description="物理隔离库位")
    posted_at: datetime | None = field(default=None, nullable=True, description="隔离过账时间")


@erp_pp_qm.entity(kind="ledger")
class PpCostSettlement(Entity):
    """生产工单标准成本 0.00 守恒结算凭证：工厂行级隔离，强制投入等于产出加废品加差异。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="CST-", description="成本结算凭证号")
    order_id: Ref[PpProductionOrder] = field(index=True, description="所属生产工单")
    plant_code: str = field(default=DEFAULT_PLANT_CODE, rls_tag=True, description="所属工厂")
    voucher_type: str = field(
        default="VOUCHER_SETTLEMENT",
        choices=("VOUCHER_SETTLEMENT", "VOUCHER_RED_REVERSAL"),
        choice_labels={"VOUCHER_SETTLEMENT": "蓝字成本结算凭证", "VOUCHER_RED_REVERSAL": "红字全额冲销凭证"},
        description="凭证类别",
    )
    accounting_period: str = field(default="2026-12", description="过账会计期间")
    direct_material_cost: Decimal = field(default=_ZERO, description="直接材料成本（元）")
    direct_labor_cost: Decimal = field(default=_ZERO, description="直接人工成本（元）")
    manufacturing_overhead: Decimal = field(default=_ZERO, description="制造费用（元）")
    finished_standard_cost: Decimal = field(default=_ZERO, description="合格成品标准入库成本（元）")
    scrap_loss_cost: Decimal = field(default=_ZERO, description="废品损失成本（元）")
    price_variance: Decimal = field(default=_ZERO, description="材料价格差异（元）")
    usage_variance: Decimal = field(default=_ZERO, description="材料用量差异（元）")
    efficiency_variance: Decimal = field(default=_ZERO, description="人工及制造费用效率差异（元）")
    variance_explanation: str = field(default="", description="成本差异逐项解释说明")
    imbalance_amount: Decimal = field(default=_ZERO, description="守恒校验残差（恒为 0.00）")
    reversed_by_id: str | None = field(default=None, nullable=True, description="关联红字冲销凭证号")
    posted_at: datetime | None = field(default=None, nullable=True, description="过账时间")
    status: str = field(
        default="CST_POSTED",
        choices=("CST_POSTED", "CST_REVERSED"),
        choice_labels={"CST_POSTED": "已过账生效", "CST_REVERSED": "已红字冲销"},
        description="凭证状态",
    )
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "CST_POSTED": ("CST_REVERSED",),
        "CST_REVERSED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {"CST_POSTED": "已过账生效", "CST_REVERSED": "已红字冲销"}


# =====================================================================
# 5. 跨岗位与外部终端协作待办（WorkItem 子类）
# =====================================================================
@erp_pp_qm.entity
class QmInspectionWorkItem(WorkItem):
    """独立质检官检验判定待办：定向派发至质检官本人实名终端收件箱。"""

    __result_model__ = QmInspectionVerdictReceipt
    item_id: str = field(primary_key=True, auto_generate=True, id_prefix="QIW-", description="质检判定待办号")
    lot_label: str = field(default="", description="关联检验批与质检官")
    batch_title: str = field(default="", description="产品批次与当前状态")
    lot_id: Ref[QmInspectionLot] = field(index=True, description="关联质量检验批")
    order_id: Ref[PpProductionOrder] = field(index=True, description="关联生产工单")
    inspector_id: str = field(choice_labels=_ACTOR_CHOICE_LABELS, description="定向指派独立质检官")


@erp_pp_qm.entity
class QmLabSignWorkItem(WorkItem):
    """外部实验室检测报告签署待办：定向派发至实验室授权签字人终端收件箱。"""

    __result_model__ = QmLabSignReceipt
    item_id: str = field(primary_key=True, auto_generate=True, id_prefix="QLW-", description="实验室签署待办号")
    lab_label: str = field(default="", description="关联检验批与委托单")
    batch_title: str = field(default="", description="产品批次与签署状态")
    lab_order_id: Ref[QmLabOrder] = field(index=True, description="关联实验室委托单")
    lot_id: Ref[QmInspectionLot] = field(index=True, description="关联质量检验批")
    signer_id: str = field(choice_labels=_ACTOR_CHOICE_LABELS, description="定向指派实验室签署人")


@erp_pp_qm.entity
class QmComplianceAlertWorkItem(WorkItem):
    """质量与内控合规升级预警待办：在争议冻结、实验室超期作废或工单重开时推送合规官处理。"""

    __result_model__ = QmExceptionReviewReceipt
    item_id: str = field(primary_key=True, auto_generate=True, id_prefix="QAW-", description="合规预警待办号")
    alert_title: str = field(default="", description="合规预警单据摘要")
    alert_status_label: str = field(default="待合规复核", description="预警处置状态")
    order_id: Ref[PpProductionOrder] = field(index=True, description="关联生产工单")
    alert_type: str = field(
        default="QUALITY_DISPUTE",
        choices=("QUALITY_DISPUTE", "LAB_ESCALATION", "ORDER_REOPEN_AUDIT", "CONCESSION_REJECTED_ALERT"),
        choice_labels={
            "QUALITY_DISPUTE": "质检判定争议冻结",
            "LAB_ESCALATION": "外部实验室超期升级",
            "ORDER_REOPEN_AUDIT": "已结算工单三方会签重开审计",
            "CONCESSION_REJECTED_ALERT": "让步特采驳回转报废备案",
        },
        description="预警类别",
    )
    detail_note: str = field(default="", description="预警详情说明")


# =====================================================================
# 6. 全局业务红线（@invariant）
# =====================================================================
@erp_pp_qm.invariant
def inv_pp_policy_statutory_lock(ctx: ReadContext) -> None:
    """政策法定红线锁定：禁止关闭强制质量放行与成本 0.00 守恒，严控抽样、时限、特采与校准宽限期参数。"""
    for p in ctx.query(PpPolicy):
        if not p.mandatory_quality_release:
            raise InvariantError("法定红线禁止关闭强制质量放行开关", code="POLICY_QUALITY_LOCK")
        if not p.strict_cost_conservation:
            raise InvariantError("法定红线禁止关闭工单成本 0.00 守恒校验", code="POLICY_COST_LOCK")
        if p.default_aql <= _ZERO or p.default_aql > Decimal("1.50"):
            raise InvariantError("默认抽样 AQL 必须在 (0, 1.50] 范围内", code="POLICY_AQL_INVALID")
        if p.inspector_sla_hours < 1 or p.lab_reminding_hours < 1 or p.lab_escalation_hours <= p.lab_reminding_hours:
            raise InvariantError("质检与实验室时限参数无效（升级时限须大于追催时限）", code="POLICY_SLA_INVALID")
        if p.concession_tier1_limit <= _ZERO or p.concession_tier2_limit <= p.concession_tier1_limit:
            raise InvariantError("让步特采分级门槛须满足 0 < 一级上限 < 二级上限", code="POLICY_CONCESSION_TIER_INVALID")
        if p.calibration_grace_days < 0 or p.calibration_grace_days > 30:
            raise InvariantError("测量设备校准宽限期必须在 0 至 30 天内", code="POLICY_CALIBRATION_GRACE_INVALID")
        _validate_period(p.closed_accounting_period)


@erp_pp_qm.invariant
def inv_material_inventory_conservation(ctx: ReadContext) -> None:
    """物料库存守恒：现有量、已预占量与质量冻结量均不得为负，总预占量不得超现有非冻结库存。"""
    for m in ctx.query(PpMaterialSpec):
        if (
            m.on_hand_qty < _ZERO
            or m.reserved_qty < _ZERO
            or m.quality_blocked_qty < _ZERO
            or m.safety_stock_qty < _ZERO
            or m.standard_unit_cost < _ZERO
        ):
            raise InvariantError(f"物料「{m.material_code}」库存数量或标准成本不得为负", code="MATERIAL_NEGATIVE_VALUE")
        if _q2(m.reserved_qty + m.quality_blocked_qty) > _q2(m.on_hand_qty):
            raise InvariantError(
                f"物料「{m.material_code}」预占量与质量冻结量之和超出当前现有库存",
                code="INVENTORY_RESERVATION_EXCEEDS_AVAILABLE",
            )


@erp_pp_qm.invariant
def inv_reservation_conservation(ctx: ReadContext) -> None:
    """物料预占核销守恒：核销完成时实领消耗量与自动释放量之和必须严格等于原预占量。"""
    for r in ctx.query(PpReservation):
        if r.reserved_qty <= _ZERO or r.consumed_qty < _ZERO or r.released_qty < _ZERO:
            raise InvariantError("预占数量必须为正，核销与释放数量不得为负", code="RESERVATION_AMOUNT_INVALID")
        if _q2(r.consumed_qty + r.released_qty) > _q2(r.reserved_qty):
            raise InvariantError("预占核销与释放之和不得超过原预占数量", code="RESERVATION_OVERFLOW")
        if r.status == "RSV_CLEARED" and _q2(r.consumed_qty + r.released_qty) != _q2(r.reserved_qty):
            raise InvariantError("已结清预占凭证必须满足 实际核销 + 自动释放 == 原预占量", code="RESERVATION_NOT_BALANCED")


@erp_pp_qm.invariant
def inv_inspection_lot_conservation(ctx: ReadContext) -> None:
    """质量检验批守恒：拆分判定之和等于报检批量，放行须具备签名与回避声明，入库量不超放行及已批特采量，免检严禁伪造实验室回传。"""
    for lot in ctx.query(QmInspectionLot):
        if lot.lot_qty <= _ZERO or lot.release_qty < _ZERO or lot.concession_qty < _ZERO or lot.scrap_qty < _ZERO:
            raise InvariantError("检验批批量必须为正，放行/特采/报废数量不得为负", code="INSPECTION_QTY_INVALID")
        if not lot.requires_lab_report and (lot.lab_report_signed or lot.lab_report_status != "LOT_LAB_EXEMPT"):
            raise InvariantError(
                "无需委托外部实验室复检的检验批严禁标记实验室报告已合格回传，复检状态须为不适用（免检）",
                code="LAB_STATUS_EXEMPT_MISMATCH",
            )
        if lot.lab_report_signed and lot.lab_report_status != "LOT_LAB_PASSED":
            raise InvariantError(
                "实验室合格报告回传标记必须与实验室复检状态保持一致",
                code="LAB_STATUS_CONSISTENCY_ERROR",
            )
        if lot.status in ("LOT_RELEASED", "LOT_CONCESSION_PENDING", "LOT_PARTIAL_RELEASED", "LOT_REJECTED"):
            if _q2(lot.release_qty + lot.concession_qty + lot.scrap_qty) != _q2(lot.lot_qty):
                raise InvariantError(
                    "检验批拆分判定必须严格满足 放行数量 + 特采数量 + 报废数量 == 报检批量",
                    code="INSPECTION_SPLIT_MISMATCH",
                )
        if lot.status in ("LOT_RELEASED", "LOT_PARTIAL_RELEASED"):
            if not lot.conflict_free_declared or not lot.inspector_signature.strip():
                raise InvariantError(
                    "放行检验批必须具备独立质检官电子签名与无利益关联声明",
                    code="INSPECTOR_SIGNATURE_OR_RECUSAL_MISSING",
                )
        approved_cap = _q2(lot.release_qty + (lot.concession_qty if lot.concession_approved else _ZERO))
        if _q2(lot.received_into_stock_qty) > approved_cap:
            raise InvariantError(
                "成品入库数量严禁超过检验批已放行与已批准特采数量之和",
                code="RECEIPT_EXCEEDS_APPROVED_QTY",
            )
        if lot.status == "LOT_REJECTED" and _q2(lot.received_into_stock_qty) > _ZERO:
            raise InvariantError("全批拒收报废的检验批严禁任何成品入库", code="REJECTED_LOT_STOCK_FORBIDDEN")
        if _q2(lot.quarantined_scrap_qty) > _q2(lot.scrap_qty):
            raise InvariantError("已隔离报废数量不得超过检验批判定报废数量", code="SCRAP_QUARANTINE_OVERFLOW")


@erp_pp_qm.invariant
def inv_cost_settlement_zero_conservation(ctx: ReadContext) -> None:
    """工单标准成本 0.00 守恒红线：材料+人工+制费 == 合格成品标准入库+废品损失+各项差异，差异非零必有解释。"""
    for s in ctx.query(PpCostSettlement):
        lhs = _q2(s.direct_material_cost + s.direct_labor_cost + s.manufacturing_overhead)
        rhs = _q2(
            s.finished_standard_cost
            + s.scrap_loss_cost
            + s.price_variance
            + s.usage_variance
            + s.efficiency_variance
        )
        diff = _q2(lhs - rhs)
        if diff != _ZERO or _q2(s.imbalance_amount) != _ZERO:
            raise InvariantError(
                f"工单成本结算凭证 {s.id} 违反 0.00 守恒等式（投入 {lhs} ≠ 产出与差异 {rhs}）",
                code="COST_CONSERVATION_BROKEN",
            )
        has_var = any(v != _ZERO for v in (s.price_variance, s.usage_variance, s.efficiency_variance))
        if has_var and not s.variance_explanation.strip():
            raise InvariantError("生产成本差异非零时必须逐项填写差异解释说明", code="VARIANCE_EXPLANATION_REQUIRED")


@erp_pp_qm.invariant
def inv_shopfloor_execution_ledgers(ctx: ReadContext) -> None:
    """领料与工序报工台账守恒：领料数量与成本严格匹配，报工工时与人工制费非负且有效。"""
    for mi in ctx.query(PpMaterialIssue):
        if mi.issued_qty <= _ZERO or mi.unit_cost < _ZERO or mi.material_cost < _ZERO:
            raise InvariantError("车间领料数量必须为正且单位成本与材料成本不得为负", code="MATERIAL_ISSUE_LEDGER_INVALID")
        if _q2(mi.issued_qty * mi.unit_cost) != _q2(mi.material_cost):
            raise InvariantError("领料直接材料成本必须严格等于 实领数量 × 标准单位成本", code="MATERIAL_ISSUE_COST_MISMATCH")
    for opr in ctx.query(PpOperationConfirmation):
        if (
            opr.reported_qty < _ZERO
            or opr.labor_hours <= _ZERO
            or opr.labor_cost < _ZERO
            or opr.overhead_cost < _ZERO
            or _q2(opr.labor_cost + opr.overhead_cost) <= _ZERO
        ):
            raise InvariantError("工序报工工时及人工制费合计必须大于零且各项非负", code="OPERATION_LEDGER_INVALID")


@erp_pp_qm.invariant
def inv_goods_receipt_and_scrap_ledgers(ctx: ReadContext) -> None:
    """成品入库与报废隔离台账守恒：成品入库必须关联已放行且带独立签名的检验批，报废台账强制物理隔离。"""
    for fgr in ctx.query(PpGoodsReceipt):
        if fgr.received_qty <= _ZERO or fgr.standard_cost_amount < _ZERO:
            raise InvariantError("成品入库数量必须大于零且标准入库成本不得为负", code="GOODS_RECEIPT_LEDGER_INVALID")
        lot = ctx.get(QmInspectionLot, fgr.lot_id)
        if lot is None or lot.status not in ("LOT_RELEASED", "LOT_PARTIAL_RELEASED"):
            raise InvariantError("成品入库凭证必须依托已放行或已拆分放行的质量检验批", code="QUALITY_RELEASE_REQUIRED")
        if not lot.conflict_free_declared or not lot.inspector_signature.strip():
            raise InvariantError("成品入库所依托检验批缺少独立质检官签名或回避声明", code="INSPECTOR_SIGNATURE_OR_RECUSAL_MISSING")
    for scr in ctx.query(PpScrapLoss):
        if scr.scrap_qty <= _ZERO or scr.scrap_loss_amount < _ZERO or not scr.quarantine_zone.strip():
            raise InvariantError("报废隔离台账必须填报正报废数量、非负废品损失与物理隔离库位", code="SCRAP_LEDGER_INVALID")


# =====================================================================
# 7. 内部业务岗位（七岗严格职责分离 + 中文岗位操作指引）
# =====================================================================
@erp_pp_qm.role
class MasterDataAdminRole(Role):
    """主数据管理员：维护物料主档、原材料补货及多层无环 BOM 版本生命周期。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "PpQmService.create_material",
        "PpQmService.replenish_raw_stock",
        "PpQmService.obsolete_material",
        "PpQmService.create_bom",
        "PpQmService.add_bom_line",
        "PpQmService.activate_bom",
        "PpQmService.obsolete_bom",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("PlannerRole",)

    @sop(trigger="主数据与多层 BOM 维护操作指引")
    def guide(self) -> str:
        """1）维护原材料、半成品、产成品主档及标准单位成本；2）原材料到货补货严禁绕过质检直接向产成品加库；3）创建草稿 BOM 并添加子件明细，激活前系统强制执行全图多层无环校验并拦截循环依赖；4）本岗位严禁排产、领料、质检放行或结算成本。"""
        return "规范维护物料与无环多层 BOM 版本，严守制造主数据红线。"


@erp_pp_qm.role
class PlannerRole(Role):
    """生产计划员：执行 MRP 净需求展开、计划订单转工单下达预占，参与二级特采与工单重开会签。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "PpQmService.run_mrp_net_requirement",
        "PpQmService.cancel_planned_order",
        "PpQmService.convert_planned_to_production_order",
        "PpQmService.release_production_order",
        "PpQmService.reserve_extra_material",
        "PpQmService.approve_concession_planner",
        "PpQmService.countersign_order_reopen",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("ShopfloorSupervisorRole", "ComplianceQualityRole")

    @sop(trigger="MRP 净需求与生产计划下达操作指引")
    def guide(self) -> str:
        """1）依据独立需求执行 MRP 净需求展开，系统自动剔除已预占与质量冻结库存；2）将计划订单转为生产工单并下达锁定子件预占，若可用非冻结库存不足则自动阻断；3）按权限参与二级让步特采联签与已结算工单重开三方会签；4）本岗位严禁修改质量冻结库存或干预质检放行。"""
        return "按可用非冻结库存精准排产下达，严禁触碰质量放行与成本过账。"


@erp_pp_qm.role
class ShopfloorSupervisorRole(Role):
    """车间主管：负责生产工单领料投产、工序报工、跨月 WIP 结转、完工触发质检及重开会签申请。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "PpQmService.issue_material",
        "PpQmService.report_operation",
        "PpQmService.carry_forward_wip",
        "PpQmService.complete_production_order",
        "PpQmService.finish_reopened_cost_adjustment",
        "PpQmService.request_order_reopen",
        "PpQmService.countersign_order_reopen",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("QualityCoordinatorRole", "CostAccountantRole")

    @sop(trigger="车间领料报工与完工报检操作指引")
    def guide(self) -> str:
        """1）凭已下达预占工单执行领料投产并同步 WMS 扣库；2）按未关账期间如实报工人工与制费，跨月未完工时执行 WIP 在制品结转；3）完工报工时系统自动生成受控质量检验批并锁定抽样方案；4）已结算或已关单工单严禁补领料补报工，确需补录须先发起三方会签并待红字冲销重开；5）严禁触碰质检判定与成品入库。"""
        return "合规组织领料报工与完工报检，严禁绕过质检或向已结算工单回灌。"


@erp_pp_qm.role
class QualityCoordinatorRole(Role):
    """质量协调员：负责派发质检批至独立质检官、48h 超期改派、委托外部实验室与发起特采申请（无放行权）。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "PpQmService.dispatch_inspection_lot",
        "PpQmService.reassign_timeout_inspector",
        "PpQmService.create_lab_order",
        "PpQmService.resend_lab_order",
        "PpQmService.create_concession_request",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("ComplianceQualityRole",)

    @sop(trigger="质量检验调度与实验室委托操作指引")
    def guide(self) -> str:
        """1）将待检质量批定向派发至独立质检官本人实名终端；2）若超过政策规定时限（默认 48 小时）未收到判定，仅可改派备用独立质检官，严禁代判或越权放行；3）按需下发外部实验室 LIMS 检测委托并在 72 小时内幂等追催重发；4）质检官判定含让步特采数量时，如实填报全部成本与损失三项明细发起分级特采审批。"""
        return "专注检验派发、超期改派与送检调度，严守一线协调员零放行权红线。"


@erp_pp_qm.role
class WarehouseSupervisorRole(Role):
    """仓库主管：仅凭独立质检官放行单或已批准让步特采单办理成品入库，并将报废品强制物理隔离。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "PpQmService.post_finished_goods_receipt",
        "PpQmService.quarantine_scrap_stock",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("ComplianceQualityRole", "CostAccountantRole")

    @sop(trigger="成品放行入库与报废隔离操作指引")
    def guide(self) -> str:
        """1）成品入库前核验检验批已处于放行或已批准特采状态、具备独立质检官电子签名与回避声明；2）特采入库必须严格核对限定客户，发往非许可客户一律拒单；3）拒收报废数量必须单独执行物理隔离入报废库，严禁混入良品库或重新放行。"""
        return "严格凭放行与已批特采单入良品库，报废品强制隔离留痕。"


@erp_pp_qm.role
class CostAccountantRole(Role):
    """成本会计：负责工单 0.00 守恒标准成本结算、归档关单、二级特采联签及红字冲销重开过账。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "PpQmService.settle_order_cost",
        "PpQmService.close_production_order",
        "PpQmService.approve_concession_cost",
        "PpQmService.countersign_order_reopen",
        "PpQmService.execute_red_reversal_and_reopen",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("ComplianceQualityRole",)

    @sop(trigger="工单标准成本结算与红字冲销操作指引")
    def guide(self) -> str:
        """1）核对全部放行入库与报废隔离已完成后，在未关账会计期间执行工单标准成本结算，系统自动核销并释放剩余预占并强校验 0.00 守恒与差异解释；2）确认无误后终态归档关单；3）已结算工单需补录时，须在三方会签齐备后先行过账红字冲销凭证方可重开；4）严禁修改 BOM、领料报工或质量判定。"""
        return "严守 0.00 成本守恒与已关账期间禁过账红线，规范办理结算与红字冲销。"


@erp_pp_qm.role
class ComplianceQualityRole(Role):
    """质量合规复核官（二道防线）：独立维护治理政策、核销外部实名签报回执、审批特采质量终审与处置异常争议。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "PpQmService.create_policy",
        "PpQmService.update_policy",
        "PpQmService.retire_policy",
        "PpQmService.apply_inspection_verdict",
        "PpQmService.apply_lab_report_receipt",
        "PpQmService.escalate_and_cancel_lab_order",
        "PpQmService.resolve_disputed_lot",
        "PpQmService.approve_concession_qa",
        "PpQmService.reject_concession",
        "PpQmService.close_compliance_alert",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("QualityCoordinatorRole",)

    @sop(trigger="二道防线质量与内控合规复核操作指引")
    def guide(self) -> str:
        """与生产计划、车间领料报工、仓库入库和成本结算严格职责分离（二道防线）：1）维护生产与质量治理政策参数，严守法定锁定红线；2）核销独立质检官与外部实验室终端回传的正式签名回执；3）超 96 小时未出报告的实验室单执行升级作废；4）按法定分级门槛终审或驳回让步特采申请，处理争议冻结检验批改派与合规预警销项。"""
        return "独立履行二道防线治理与质量合规复核职责，绝不兼办一线生产、入库或财务记账。"


# =====================================================================
# 8. 核心业务服务（中文表单描述 + Ref 下拉选择器）
# =====================================================================
@erp_pp_qm.service
class PpQmService(Service):
    """企业生产计划、多层 BOM 与质量管理核心受控业务服务。"""

    # ---- 8.1 政策与主数据治理 ----
    @op(readonly=False, roles=("ComplianceQualityRole", "admin"))
    def create_policy(
        self,
        tx: TxContext,
        *,
        policy_name: Annotated[str, field(default="制造业 ISO 9001 与标准成本标准政策", description="政策名称")] = "制造业 ISO 9001 与标准成本标准政策",
        default_aql: Annotated[Decimal, field(default=Decimal("0.65"), description="默认抽样 AQL（最高 1.50）")] = Decimal("0.65"),
        default_inspection_level: Annotated[
            str,
            field(
                default="II",
                choices=("I", "II", "III"),
                choice_labels={"I": "一般检验水平 I", "II": "一般检验水平 II", "III": "一般检验水平 III"},
                description="国标抽样检验水平（GB/T 2828.1）",
            ),
        ] = "II",
        inspector_sla_hours: Annotated[int, field(default=48, description="质检超期改派时限/小时")] = 48,
        lab_reminding_hours: Annotated[int, field(default=72, description="实验室追催时限/小时")] = 72,
        lab_escalation_hours: Annotated[int, field(default=96, description="实验室升级作废时限/小时")] = 96,
        concession_tier1_limit: Annotated[Decimal, field(default=Decimal("5000.00"), description="特采一级授权上限/元")] = Decimal("5000.00"),
        concession_tier2_limit: Annotated[Decimal, field(default=Decimal("50000.00"), description="特采二级联签上限/元")] = Decimal("50000.00"),
        calibration_grace_days: Annotated[int, field(default=30, description="设备校准宽限天数/天（0至30天）")] = 30,
        closed_accounting_period: Annotated[str, field(default="2026-01", description="已关账会计期间（YYYY-MM）")] = "2026-01",
    ) -> PolicyCreateResult:
        """创建生产与质量治理政策：默认锁定强制质量放行与工单成本 0.00 守恒红线。"""
        closed_p = _validate_period(closed_accounting_period)
        p = PpPolicy(
            policy_name=policy_name.strip() or "制造业 ISO 9001 与标准成本标准政策",
            mandatory_quality_release=True,
            strict_cost_conservation=True,
            default_aql=_q2(default_aql),
            default_inspection_level=default_inspection_level,
            inspector_sla_hours=inspector_sla_hours,
            lab_reminding_hours=lab_reminding_hours,
            lab_escalation_hours=lab_escalation_hours,
            concession_tier1_limit=_q2(concession_tier1_limit),
            concession_tier2_limit=_q2(concession_tier2_limit),
            calibration_grace_days=calibration_grace_days,
            closed_accounting_period=closed_p,
            effective_from=_as_utc(tx.now),
            status="POLICY_ACTIVE",
        )
        tx.add(p)
        return PolicyCreateResult(
            policy_id=p.id,
            policy_name=p.policy_name,
            closed_accounting_period=p.closed_accounting_period,
        )

    @op(readonly=False, roles=("ComplianceQualityRole", "admin"))
    def update_policy(
        self,
        tx: TxContext,
        *,
        policy_id: Annotated[Ref.where(PpPolicy, status="POLICY_ACTIVE"), field(description="生效中的治理政策")],
        default_aql: Annotated[Decimal, field(default=Decimal("0.65"), description="调整后默认 AQL")] = Decimal("0.65"),
        calibration_grace_days: Annotated[int, field(default=30, description="调整后校准宽限天数/天")] = 30,
        closed_accounting_period: Annotated[str, field(default="2026-01", description="调整后已关账期间（YYYY-MM）")] = "2026-01",
        mandatory_quality_release: Annotated[bool, field(default=True, description="是否保持强制质量放行（红线锁定不可关）")] = True,
        strict_cost_conservation: Annotated[bool, field(default=True, description="是否保持成本 0.00 守恒（红线锁定不可关）")] = True,
    ) -> PolicyUpdateResult:
        """调整治理政策参数：严守法定红线锁定，违规关闭强制校验或超标参数将自动拦截。"""
        p = tx.require(PpPolicy, policy_id)
        if p.status != "POLICY_ACTIVE":
            raise InvariantError("已废止政策不可修改", code="POLICY_RETIRED")
        p.default_aql = _q2(default_aql)
        p.calibration_grace_days = calibration_grace_days
        p.closed_accounting_period = _validate_period(closed_accounting_period)
        p.mandatory_quality_release = mandatory_quality_release
        p.strict_cost_conservation = strict_cost_conservation
        return PolicyUpdateResult(
            policy_id=p.id,
            default_aql=str(p.default_aql),
            calibration_grace_days=p.calibration_grace_days,
            closed_accounting_period=p.closed_accounting_period,
        )

    @op(readonly=False, roles=("ComplianceQualityRole", "admin"))
    def retire_policy(
        self,
        tx: TxContext,
        *,
        policy_id: Annotated[Ref.where(PpPolicy, status="POLICY_ACTIVE"), field(description="待废止治理政策")],
    ) -> PolicyStatusResult:
        """废止历史治理政策：废止历史生产质量治理政策，禁止新排产单继续引用。"""
        p = tx.require(PpPolicy, policy_id)
        if p.status != "POLICY_ACTIVE":
            raise InvariantError("该政策已处于废止状态", code="POLICY_ALREADY_RETIRED")
        p.status = "POLICY_RETIRED"
        p.effective_to = _as_utc(tx.now)
        return PolicyStatusResult(policy_id=p.id, status=p.status)

    @op(readonly=False, roles=("MasterDataAdminRole", "admin"))
    def create_material(
        self,
        tx: TxContext,
        *,
        material_code: Annotated[str, field(description="物料编码（如 FG-MOTOR-100）")],
        material_name: Annotated[str, field(description="物料名称")],
        material_type: Annotated[
            str,
            field(
                default="MAT_RAW",
                choices=("MAT_RAW", "MAT_SEMI", "MAT_FINISHED"),
                choice_labels={"MAT_RAW": "原材料", "MAT_SEMI": "半成品", "MAT_FINISHED": "产成品"},
                description="物料类别",
            ),
        ] = "MAT_RAW",
        uom: Annotated[str, field(default="件", description="计量单位")] = "件",
        standard_unit_cost: Annotated[Decimal, field(default=Decimal("100.00"), description="标准单位成本/元")] = Decimal("100.00"),
        on_hand_qty: Annotated[Decimal, field(default=_ZERO, description="期初现有库存数量")] = _ZERO,
        quality_blocked_qty: Annotated[Decimal, field(default=_ZERO, description="期初质量冻结数量")] = _ZERO,
        safety_stock_qty: Annotated[Decimal, field(default=_ZERO, description="安全库存数量")] = _ZERO,
    ) -> MaterialCreateResult:
        """创建物料主档：校验编码唯一与库存守恒，质量冻结量独立隔离不计入可用量。"""
        code = material_code.strip()
        name = material_name.strip()
        if not code or not name:
            raise InvariantError("物料编码与物料名称均不能为空", code="MATERIAL_INFO_REQUIRED")
        if tx.query(PpMaterialSpec, material_code=code):
            raise InvariantError(f"物料编码「{code}」已存在，请勿重复建档", code="DUPLICATE_MATERIAL_CODE")
        m = PpMaterialSpec(
            material_code=code,
            material_name=name,
            material_type=material_type,
            uom=uom.strip() or "件",
            standard_unit_cost=_q2(standard_unit_cost),
            on_hand_qty=_q2(on_hand_qty),
            reserved_qty=_ZERO,
            quality_blocked_qty=_q2(quality_blocked_qty),
            safety_stock_qty=_q2(safety_stock_qty),
            status="MAT_ACTIVE",
        )
        tx.add(m)
        return MaterialCreateResult(
            material_id=m.id,
            material_code=m.material_code,
            available_qty=str(_q2(m.on_hand_qty - m.quality_blocked_qty)),
        )

    @op(readonly=False, roles=("MasterDataAdminRole", "admin"))
    def replenish_raw_stock(
        self,
        tx: TxContext,
        *,
        material_id: Annotated[Ref.where(PpMaterialSpec, status="MAT_ACTIVE"), field(description="原材料或半成品物料")],
        add_qty: Annotated[Decimal, field(description="补货入库数量")],
    ) -> MaterialReplenishResult:
        """登记原材料或半成品期初补货：产成品严禁绕过质量检验批直接补货加库。"""
        m = tx.require(PpMaterialSpec, material_id)
        if m.status != "MAT_ACTIVE":
            raise InvariantError("已停用物料不可补货", code="MATERIAL_OBSOLETE")
        if m.material_type == "MAT_FINISHED":
            raise InvariantError("产成品严禁绕过生产完工与独立质量放行直接手工加库", code="FINISHED_DIRECT_STOCK_FORBIDDEN")
        qty = _q2(add_qty)
        if qty <= _ZERO:
            raise InvariantError("补货数量必须大于零", code="REPLENISH_QTY_INVALID")
        m.on_hand_qty = _q2(m.on_hand_qty + qty)
        avail = _q2(m.on_hand_qty - m.reserved_qty - m.quality_blocked_qty)
        return MaterialReplenishResult(
            material_id=m.id,
            on_hand_qty=str(m.on_hand_qty),
            available_qty=str(avail),
        )

    @op(readonly=False, roles=("MasterDataAdminRole", "admin"))
    def obsolete_material(
        self,
        tx: TxContext,
        *,
        material_id: Annotated[Ref.where(PpMaterialSpec, status="MAT_ACTIVE"), field(description="待停用物料主档")],
    ) -> MaterialStatusResult:
        """停用物料主档：存在有效预占或质量冻结库存的物料禁止停用。"""
        m = tx.require(PpMaterialSpec, material_id)
        if m.status != "MAT_ACTIVE":
            raise InvariantError("该物料已处于停用状态", code="MATERIAL_ALREADY_OBSOLETE")
        if m.reserved_qty > _ZERO or m.quality_blocked_qty > _ZERO:
            raise InvariantError("物料尚存有效预占或质量冻结库存，禁止停用", code="MATERIAL_HAS_ACTIVE_LOCK")
        m.status = "MAT_OBSOLETE"
        return MaterialStatusResult(material_id=m.id, status=m.status)

    @op(readonly=False, roles=("MasterDataAdminRole", "admin"))
    def create_bom(
        self,
        tx: TxContext,
        *,
        bom_code: Annotated[str, field(description="BOM 编码（如 BOM-MOTOR-100）")],
        parent_material_id: Annotated[Ref.where(PpMaterialSpec, status="MAT_ACTIVE"), field(description="父项产成品或半成品物料")],
        version: Annotated[str, field(default="V1.0", description="版本号")] = "V1.0",
        base_qty: Annotated[Decimal, field(default=Decimal("1.00"), description="基准产出数量")] = Decimal("1.00"),
        std_labor_cost_per_unit: Annotated[Decimal, field(default=Decimal("50.00"), description="单位标准人工成本/元")] = Decimal("50.00"),
        std_overhead_cost_per_unit: Annotated[Decimal, field(default=Decimal("30.00"), description="单位标准制造费用/元")] = Decimal("30.00"),
    ) -> BomCreateResult:
        """创建草稿态多层 BOM 版本主档：待维护子件明细并通过无环校验后方可激活。"""
        parent = tx.require(PpMaterialSpec, parent_material_id)
        if parent.status != "MAT_ACTIVE":
            raise InvariantError("父项物料已停用，不可创建 BOM", code="PARENT_MATERIAL_OBSOLETE")
        if parent.material_type == "MAT_RAW":
            raise InvariantError("纯原材料不得作为多层 BOM 父项", code="RAW_MATERIAL_CANNOT_HAVE_BOM")
        if _q2(base_qty) <= _ZERO or _q2(std_labor_cost_per_unit) < _ZERO or _q2(std_overhead_cost_per_unit) < _ZERO:
            raise InvariantError("基准产出须为正且单位人工及制费不得为负", code="BOM_PARAM_INVALID")
        plant = str(tx.actor.rls_tags.get("plant_code") or DEFAULT_PLANT_CODE)
        code_clean = bom_code.strip() or f"BOM-{parent.material_code}"
        ver_clean = version.strip() or "V1.0"
        bom = PpBomHeader(
            bom_code=code_clean,
            bom_name=f"{parent.material_name} {code_clean}",
            parent_material_id=parent.id,
            version=ver_clean,
            plant_code=plant,
            base_qty=_q2(base_qty),
            std_labor_cost_per_unit=_q2(std_labor_cost_per_unit),
            std_overhead_cost_per_unit=_q2(std_overhead_cost_per_unit),
            status="BOM_DRAFT",
        )
        tx.add(bom)
        return BomCreateResult(bom_id=bom.id, bom_code=bom.bom_code, status=bom.status)

    @op(readonly=False, roles=("MasterDataAdminRole", "admin"))
    def add_bom_line(
        self,
        tx: TxContext,
        *,
        bom_id: Annotated[Ref.where(PpBomHeader, status="BOM_DRAFT"), field(description="草稿态 BOM 版本")],
        component_material_id: Annotated[Ref.where(PpMaterialSpec, status="MAT_ACTIVE"), field(description="子件物料")],
        qty_per_base: Annotated[Decimal, field(description="每基准产出的标准子件用量")],
        scrap_rate: Annotated[Decimal, field(default=_ZERO, description="标准工艺损耗率（0 至 0.50）")] = _ZERO,
        is_critical_component: Annotated[bool, field(default=False, description="是否关键安全件")] = False,
    ) -> BomLineAddResult:
        """向草稿态 BOM 添加子件明细：阻断直接自引用与已激活版本篡改。"""
        bom = tx.require(PpBomHeader, bom_id)
        if bom.status != "BOM_DRAFT":
            raise InvariantError("仅草稿态 BOM 允许编辑子件明细，已激活版本不可直接篡改", code="BOM_NOT_DRAFT")
        comp = tx.require(PpMaterialSpec, component_material_id)
        if comp.status != "MAT_ACTIVE":
            raise InvariantError("已停用物料禁止加入 BOM 子件", code="COMPONENT_MATERIAL_OBSOLETE")
        if comp.id == bom.parent_material_id:
            raise InvariantError("检测到 BOM 直接自引用循环，禁止添加", code="BOM_CYCLE_DETECTED")
        q = _q2(qty_per_base)
        sr = _q2(scrap_rate)
        if q <= _ZERO or sr < _ZERO or sr > Decimal("0.50"):
            raise InvariantError("子件单耗必须大于零且工艺损耗率必须在 0 至 0.50 之间", code="BOM_LINE_INVALID")
        if tx.query(PpBomLine, bom_id=bom.id, component_material_id=comp.id):
            raise InvariantError(f"子件「{comp.material_code}」已存在于当前 BOM 中", code="DUPLICATE_BOM_LINE")
        line = PpBomLine(
            bom_id=bom.id,
            component_material_id=comp.id,
            qty_per_base=q,
            scrap_rate=sr,
            is_critical_component=is_critical_component,
        )
        tx.add(line)
        return BomLineAddResult(bom_line_id=line.id, bom_id=bom.id, component_code=comp.material_code)

    @op(readonly=False, roles=("MasterDataAdminRole", "admin"))
    def activate_bom(
        self,
        tx: TxContext,
        *,
        bom_id: Annotated[Ref.where(PpBomHeader, status="BOM_DRAFT"), field(description="待激活草稿 BOM 版本")],
    ) -> BomActivateResult:
        """激活多层 BOM 版本：强制执行全图多层无环校验，检测到循环依赖立即阻断。"""
        bom = tx.require(PpBomHeader, bom_id)
        if bom.status != "BOM_DRAFT":
            raise InvariantError("仅草稿态 BOM 可执行激活", code="BOM_NOT_DRAFT")
        lines = tx.query(PpBomLine, bom_id=bom.id)
        if not lines:
            raise InvariantError("空 BOM 不得激活，请至少维护一条子件明细", code="BOM_EMPTY_LINES")
        for ln in lines:
            comp = tx.require(PpMaterialSpec, ln.component_material_id)
            if comp.status != "MAT_ACTIVE":
                raise InvariantError(f"子件「{comp.material_code}」已停用，禁止激活 BOM", code="COMPONENT_MATERIAL_OBSOLETE")
        cycle = _detect_bom_cycle(tx, bom.id, bom.parent_material_id)
        if cycle is not None:
            codes = []
            for mid in cycle:
                mat = tx.get(PpMaterialSpec, mid)
                codes.append(mat.material_code if mat is not None else mid)
            raise InvariantError(
                f"检测到多层 BOM 循环依赖（{' -> '.join(codes)}），严格阻断版本发布",
                code="BOM_CYCLE_DETECTED",
            )
        bom.status = "BOM_ACTIVE"
        bom.effective_from = _as_utc(tx.now)
        return BomActivateResult(bom_id=bom.id, bom_code=bom.bom_code, status=bom.status, line_count=len(lines))

    @op(readonly=False, roles=("MasterDataAdminRole", "admin"))
    def obsolete_bom(
        self,
        tx: TxContext,
        *,
        bom_id: Annotated[Ref[PpBomHeader], field(description="待停用 BOM 版本")],
    ) -> BomStatusResult:
        """停用草稿或历史 BOM 版本：已停用版本不可再用于排产展开。"""
        bom = tx.require(PpBomHeader, bom_id)
        if bom.status == "BOM_OBSOLETE":
            raise InvariantError("该 BOM 版本已处于停用状态", code="BOM_ALREADY_OBSOLETE")
        bom.status = "BOM_OBSOLETE"
        bom.effective_to = _as_utc(tx.now)
        return BomStatusResult(bom_id=bom.id, status=bom.status)

    # ---- 8.2 MRP 净需求展开、计划订单与生产工单下达 ----
    @op(readonly=False, roles=("PlannerRole", "admin"))
    def run_mrp_net_requirement(
        self,
        tx: TxContext,
        *,
        material_id: Annotated[Ref.where(PpMaterialSpec, status="MAT_ACTIVE"), field(description="目标产成品物料")],
        bom_id: Annotated[Ref.where(PpBomHeader, status="BOM_ACTIVE"), field(description="已激活多层 BOM 版本")],
        policy_id: Annotated[Ref.where(PpPolicy, status="POLICY_ACTIVE"), field(description="适用生产质量治理政策")],
        demand_source: Annotated[str, field(description="需求来源（销售订单号或生产预测号）")],
        gross_requirement_qty: Annotated[Decimal, field(description="独立毛需求数量")],
    ) -> MrpPlanResult:
        """执行 MRP 净需求展开：严格以 现有量 - 已预占量 - 质量冻结量 为可用基数生成计划订单。"""
        mat = tx.require(PpMaterialSpec, material_id)
        bom = tx.require(PpBomHeader, bom_id)
        pol = tx.require(PpPolicy, policy_id)
        if bom.status != "BOM_ACTIVE" or bom.parent_material_id != mat.id:
            raise InvariantError("所选 BOM 必须处于已激活状态且父项与目标产成品一致", code="MRP_BOM_MISMATCH")
        if pol.status != "POLICY_ACTIVE":
            raise InvariantError("所选治理政策已废止", code="POLICY_NOT_ACTIVE")
        gross = _q2(gross_requirement_qty)
        if gross <= _ZERO:
            raise InvariantError("MRP 毛需求数量必须大于零", code="MRP_DEMAND_INVALID")
        src = demand_source.strip()
        if not src:
            raise InvariantError("需求来源编号不能为空", code="MRP_SOURCE_REQUIRED")
        avail_base = _q2(mat.on_hand_qty - mat.reserved_qty - mat.quality_blocked_qty)
        net_req = _q2(max(_ZERO, gross + mat.safety_stock_qty - avail_base))
        if net_req <= _ZERO:
            raise InvariantError(
                f"当前可用非冻结库存 {avail_base} 已满足毛需求与安全库存，无需生成净需求计划订单",
                code="MRP_NO_NET_REQUIREMENT",
            )
        po = PpPlannedOrder(
            plan_title=f"需求 {src}",
            plan_status_label="已排产",
            material_id=mat.id,
            bom_id=bom.id,
            policy_id=pol.id,
            demand_source=src,
            gross_requirement_qty=gross,
            available_base_qty=avail_base,
            net_requirement_qty=net_req,
            planned_qty=net_req,
            status="PLO_PLANNED",
        )
        tx.add(po)
        return MrpPlanResult(
            planned_order_id=po.id,
            available_base_qty=str(avail_base),
            net_requirement_qty=str(net_req),
            status=po.status,
        )

    @op(readonly=False, roles=("PlannerRole", "admin"))
    def cancel_planned_order(
        self,
        tx: TxContext,
        *,
        planned_order_id: Annotated[Ref.where(PpPlannedOrder, status="PLO_PLANNED"), field(description="待取消计划订单")],
    ) -> PlannedOrderStatusResult:
        """取消未转工单计划订单：取消尚未转为生产工单的计划订单。"""
        po = tx.require(PpPlannedOrder, planned_order_id)
        if po.status != "PLO_PLANNED":
            raise InvariantError("仅已排产未转工单的计划订单可以取消", code="PLANNED_ORDER_NOT_CANCELLABLE")
        po.status = "PLO_CANCELLED"
        po.plan_status_label = "已取消"
        return PlannedOrderStatusResult(planned_order_id=po.id, status=po.status)

    @op(readonly=False, roles=("PlannerRole", "admin"))
    def convert_planned_to_production_order(
        self,
        tx: TxContext,
        *,
        planned_order_id: Annotated[Ref.where(PpPlannedOrder, status="PLO_PLANNED"), field(description="待转工单的计划订单")],
        batch_no: Annotated[str, field(description="唯一生产批次号（如 LOT-202612-001）")],
        accounting_period: Annotated[str, field(default="2026-12", description="归属会计期间（YYYY-MM）")] = "2026-12",
    ) -> ProductionOrderCreateResult:
        """计划订单转生产工单承诺：校验批次号唯一性与会计期间未关账。"""
        po = tx.require(PpPlannedOrder, planned_order_id)
        if po.status != "PLO_PLANNED":
            raise InvariantError("仅已排产状态的计划订单可转为生产工单", code="PLANNED_ORDER_NOT_PLANNED")
        pol = tx.require(PpPolicy, po.policy_id)
        period = _validate_period(accounting_period)
        if period <= pol.closed_accounting_period:
            raise InvariantError(
                f"会计期间 {period} 已早于或等于关账期间 {pol.closed_accounting_period}，禁止建单",
                code="ACCOUNTING_PERIOD_CLOSED",
            )
        bno = batch_no.strip()
        if not bno:
            raise InvariantError("生产批次号不能为空", code="BATCH_NO_REQUIRED")
        if tx.query(PpProductionOrder, batch_no=bno):
            raise InvariantError(f"生产批次号「{bno}」已存在，严禁重复批次号", code="DUPLICATE_BATCH_NO")
        po.status = "PLO_CONVERTED"
        po.plan_status_label = "已转工单"
        mo = PpProductionOrder(
            order_title=f"批次 {bno}",
            order_status_label="已创建",
            planned_order_id=po.id,
            material_id=po.material_id,
            bom_id=po.bom_id,
            policy_id=po.policy_id,
            batch_no=bno,
            planned_qty=po.planned_qty,
            accounting_period=period,
            status="MO_CREATED",
        )
        tx.add(mo)
        return ProductionOrderCreateResult(
            order_id=mo.id,
            batch_no=mo.batch_no,
            planned_qty=str(mo.planned_qty),
            status=mo.status,
        )

    @op(readonly=False, roles=("PlannerRole", "admin"))
    def release_production_order(
        self,
        tx: TxContext,
        *,
        order_id: Annotated[Ref.where(PpProductionOrder, status="MO_CREATED"), field(description="待下达生产工单")],
    ) -> ProductionOrderReleaseResult:
        """下达生产工单并锁定子件预占：严格按非冻结可用库存校核，超量预占直接拦截。"""
        mo = tx.require(PpProductionOrder, order_id)
        if mo.status != "MO_CREATED":
            raise InvariantError("仅已创建状态的生产工单可以下达", code="ORDER_NOT_CREATED")
        bom = tx.require(PpBomHeader, mo.bom_id)
        if bom.status != "BOM_ACTIVE":
            raise InvariantError("工单关联的 BOM 版本已非激活状态，禁止下达", code="BOM_NOT_ACTIVE")
        lines = tx.query(PpBomLine, bom_id=bom.id)
        if not lines:
            raise InvariantError("工单关联的 BOM 无子件明细", code="BOM_EMPTY_LINES")
        created_res: list[str] = []
        ratio = mo.planned_qty / bom.base_qty
        for ln in lines:
            comp = tx.require(PpMaterialSpec, ln.component_material_id)
            req_qty = _q2(ratio * ln.qty_per_base * (Decimal("1.00") + ln.scrap_rate))
            avail = _q2(comp.on_hand_qty - comp.reserved_qty - comp.quality_blocked_qty)
            if req_qty > avail:
                raise InvariantError(
                    f"子件「{comp.material_code}」可用非冻结库存不足（需预占 {req_qty}，可用 {avail}，质量冻结 {comp.quality_blocked_qty}），禁止超量预占",
                    code="INSUFFICIENT_AVAILABLE_INVENTORY",
                )
            comp.reserved_qty = _q2(comp.reserved_qty + req_qty)
            rsv = PpReservation(
                summary_title=f"{mo.id}·{comp.material_name}×{req_qty}",
                order_id=mo.id,
                material_id=comp.id,
                reserved_qty=req_qty,
                consumed_qty=_ZERO,
                released_qty=_ZERO,
                status="RSV_ACTIVE",
            )
            tx.add(rsv)
            created_res.append(rsv.id)
        mo.status = "MO_RELEASED"
        mo.order_status_label = "已下达预占"
        return ProductionOrderReleaseResult(order_id=mo.id, status=mo.status, reservation_ids=created_res)

    @op(readonly=False, roles=("PlannerRole", "admin"))
    def reserve_extra_material(
        self,
        tx: TxContext,
        *,
        order_id: Annotated[Ref[PpProductionOrder], field(description="在制生产工单")],
        material_id: Annotated[Ref.where(PpMaterialSpec, status="MAT_ACTIVE"), field(description="追加预占的子件物料")],
        extra_qty: Annotated[Decimal, field(description="追加预占数量")],
    ) -> ExtraReservationResult:
        """追加在制工单物料预占：为已下达或重开在制工单追加受控物料预占，已结算及关单工单严禁追加。"""
        mo = tx.require(PpProductionOrder, order_id)
        if mo.status not in ("MO_RELEASED", "MO_IN_PRODUCTION"):
            raise InvariantError("仅已下达或生产中工单允许追加物料预占", code="ORDER_NOT_ACTIVE_FOR_RESERVATION")
        qty = _q2(extra_qty)
        if qty <= _ZERO:
            raise InvariantError("追加预占数量必须大于零", code="RESERVATION_AMOUNT_INVALID")
        comp = tx.require(PpMaterialSpec, material_id)
        avail = _q2(comp.on_hand_qty - comp.reserved_qty - comp.quality_blocked_qty)
        if qty > avail:
            raise InvariantError(
                f"物料「{comp.material_code}」可用非冻结库存不足（需求 {qty}，可用 {avail}）",
                code="INSUFFICIENT_AVAILABLE_INVENTORY",
            )
        comp.reserved_qty = _q2(comp.reserved_qty + qty)
        rsv = PpReservation(
            summary_title=f"{mo.id}·{comp.material_name}追加×{qty}",
            order_id=mo.id,
            material_id=comp.id,
            reserved_qty=qty,
            consumed_qty=_ZERO,
            released_qty=_ZERO,
            status="RSV_ACTIVE",
        )
        tx.add(rsv)
        return ExtraReservationResult(reservation_id=rsv.id, order_id=mo.id, reserved_qty=str(rsv.reserved_qty))

    # ---- 8.3 车间领料、报工、跨月 WIP 结转与完工触发质检 ----
    @op(readonly=False, roles=("ShopfloorSupervisorRole", "admin"))
    def issue_material(
        self,
        tx: TxContext,
        *,
        order_id: Annotated[Ref[PpProductionOrder], field(description="生产工单")],
        reservation_id: Annotated[Ref.where(PpReservation, status="RSV_ACTIVE"), field(description="对应有效物料预占凭证")],
        qty: Annotated[Decimal, field(description="本次实领数量")],
    ) -> MaterialIssueResult:
        """车间领料出库：核销预占、扣减库存储备、累计工单直接材料成本并同步 WMS，严禁已结算工单补领料。"""
        mo = tx.require(PpProductionOrder, order_id)
        if mo.status in ("MO_SETTLED", "MO_CLOSED", "MO_REOPEN_PENDING"):
            raise InvariantError("已结算、重开会签中或已归档关单的工单严禁领料或补领料", code="SETTLED_ORDER_ISSUE_FORBIDDEN")
        if mo.status not in ("MO_RELEASED", "MO_IN_PRODUCTION"):
            raise InvariantError("仅已下达或生产中状态的工单可以领料", code="ORDER_STAGE_INVALID_FOR_ISSUE")
        rsv = tx.require(PpReservation, reservation_id)
        if rsv.order_id != mo.id or rsv.status != "RSV_ACTIVE":
            raise InvariantError("预占凭证与当前工单不匹配或已核销", code="RESERVATION_MISMATCH")
        q = _q2(qty)
        remaining = _q2(rsv.reserved_qty - rsv.consumed_qty - rsv.released_qty)
        if q <= _ZERO or q > remaining:
            raise InvariantError(f"领料数量必须大于零且不得超过剩余可领预占量 {remaining}", code="ISSUE_EXCEEDS_RESERVATION")
        comp = tx.require(PpMaterialSpec, rsv.material_id)
        cost = _q2(q * comp.standard_unit_cost)
        comp.on_hand_qty = _q2(comp.on_hand_qty - q)
        comp.reserved_qty = _q2(comp.reserved_qty - q)
        rsv.consumed_qty = _q2(rsv.consumed_qty + q)
        mo.issued_material_cost = _q2(mo.issued_material_cost + cost)
        if mo.status == "MO_RELEASED":
            mo.status = "MO_IN_PRODUCTION"
            mo.order_status_label = "车间生产中"
        plant = str(tx.actor.rls_tags.get("plant_code") or DEFAULT_PLANT_CODE)
        mi = PpMaterialIssue(
            order_id=mo.id,
            reservation_id=rsv.id,
            material_id=comp.id,
            plant_code=plant,
            issued_qty=q,
            unit_cost=comp.standard_unit_cost,
            material_cost=cost,
            issued_at=_as_utc(tx.now),
        )
        tx.add(mi)
        tx.emit_service_call(
            PpWmsWarehouseApi,
            "issue_material",
            params={
                "issue_id": mi.id,
                "order_id": mo.id,
                "material_code": comp.material_code,
                "qty": q,
                "material_cost": cost,
                "idem_key": f"wms-mi-{mi.id}",
            },
            idempotency_key=f"wms-mi-{mi.id}",
            dead_letter_role="ComplianceQualityRole",
        )
        return MaterialIssueResult(
            issue_id=mi.id,
            material_cost=str(cost),
            order_material_cost=str(mo.issued_material_cost),
        )

    @op(readonly=False, roles=("ShopfloorSupervisorRole", "admin"))
    def report_operation(
        self,
        tx: TxContext,
        *,
        order_id: Annotated[Ref[PpProductionOrder], field(description="生产工单")],
        operation_seq: Annotated[int, field(default=10, description="工序号")] = 10,
        work_center: Annotated[str, field(default="精密总装中心", description="工作中心名称")] = "精密总装中心",
        reported_qty: Annotated[Decimal, field(description="本次工序报工数量")],
        labor_hours: Annotated[Decimal, field(description="实耗人工工时/小时")],
        labor_cost: Annotated[Decimal, field(description="归集直接人工成本/元")],
        overhead_cost: Annotated[Decimal, field(description="分摊制造费用/元")],
        accounting_period: Annotated[str, field(default="2026-12", description="报工会计期间（YYYY-MM）")] = "2026-12",
    ) -> OperationReportResult:
        """车间工序报工：校验未关账期间并归集直接人工与制造费用，严禁已结算工单补报工。"""
        mo = tx.require(PpProductionOrder, order_id)
        if mo.status in ("MO_SETTLED", "MO_CLOSED", "MO_REOPEN_PENDING"):
            raise InvariantError("已结算、重开会签中或已关单工单严禁补报工", code="SETTLED_ORDER_REPORT_FORBIDDEN")
        if mo.status not in ("MO_RELEASED", "MO_IN_PRODUCTION"):
            raise InvariantError("仅已下达或生产中工单允许工序报工", code="ORDER_STAGE_INVALID_FOR_REPORT")
        pol = tx.require(PpPolicy, mo.policy_id)
        period = _validate_period(accounting_period)
        if period <= pol.closed_accounting_period:
            raise InvariantError(f"会计期间 {period} 已关账，禁止报工过账", code="ACCOUNTING_PERIOD_CLOSED")
        rq = _q2(reported_qty)
        hrs = _q2(labor_hours)
        lc = _q2(labor_cost)
        oc = _q2(overhead_cost)
        if rq < _ZERO or hrs <= _ZERO or lc < _ZERO or oc < _ZERO or (lc + oc) <= _ZERO:
            raise InvariantError("报工工时与人工制费合计必须大于零且各项非负", code="OPERATION_COST_INVALID")
        mo.reported_labor_cost = _q2(mo.reported_labor_cost + lc)
        mo.reported_overhead_cost = _q2(mo.reported_overhead_cost + oc)
        mo.accounting_period = period
        if mo.status == "MO_RELEASED":
            mo.status = "MO_IN_PRODUCTION"
            mo.order_status_label = "车间生产中"
        plant = str(tx.actor.rls_tags.get("plant_code") or DEFAULT_PLANT_CODE)
        opr = PpOperationConfirmation(
            order_id=mo.id,
            plant_code=plant,
            operation_seq=operation_seq,
            work_center=work_center.strip() or "精密总装中心",
            reported_qty=rq,
            labor_hours=hrs,
            labor_cost=lc,
            overhead_cost=oc,
            accounting_period=period,
            confirmed_at=_as_utc(tx.now),
        )
        tx.add(opr)
        return OperationReportResult(
            confirmation_id=opr.id,
            order_labor_cost=str(mo.reported_labor_cost),
            order_overhead_cost=str(mo.reported_overhead_cost),
        )

    @op(readonly=False, roles=("ShopfloorSupervisorRole", "admin"))
    def carry_forward_wip(
        self,
        tx: TxContext,
        *,
        order_id: Annotated[Ref.where(PpProductionOrder, status="MO_IN_PRODUCTION"), field(description="跨月在制生产工单")],
        next_accounting_period: Annotated[str, field(description="结转至下月会计期间（YYYY-MM）")],
    ) -> WipCarryForwardResult:
        """跨月部分报工在制品结转：将已发生材料、人工与制费结转至在制品，不提前确认成品标准成本或差异。"""
        mo = tx.require(PpProductionOrder, order_id)
        if mo.status != "MO_IN_PRODUCTION":
            raise InvariantError("仅生产中在制工单可执行跨月在制品结转", code="WIP_STAGE_INVALID")
        next_p = _validate_period(next_accounting_period)
        if next_p <= mo.accounting_period:
            raise InvariantError(f"下期会计期间 {next_p} 必须晚于当前期间 {mo.accounting_period}", code="WIP_NEXT_PERIOD_INVALID")
        wip = _q2(mo.issued_material_cost + mo.reported_labor_cost + mo.reported_overhead_cost)
        if wip <= _ZERO:
            raise InvariantError("尚未归集任何材料、人工或制费，无需结转在制品", code="WIP_ZERO_AMOUNT")
        mo.wip_carried_amount = wip
        mo.accounting_period = next_p
        return WipCarryForwardResult(
            order_id=mo.id,
            wip_carried_amount=str(mo.wip_carried_amount),
            accounting_period=mo.accounting_period,
        )

    @op(readonly=False, roles=("ShopfloorSupervisorRole", "admin"))
    def complete_production_order(
        self,
        tx: TxContext,
        *,
        order_id: Annotated[Ref.where(PpProductionOrder, status="MO_IN_PRODUCTION"), field(description="待完工报检的生产工单")],
        completed_qty: Annotated[Decimal, field(description="本次完工报检数量")],
        device_code: Annotated[str, field(default="CMM-三坐标-01", description="测量设备编号")] = "CMM-三坐标-01",
        device_calibrated_until: Annotated[datetime, field(description="测量设备校准有效期至")] = datetime(2027, 12, 31, tzinfo=timezone.utc),
        requires_lab_report: Annotated[bool, field(default=False, description="是否必须外部实验室复检")] = False,
        grace_reviewer_cert_no: Annotated[str, field(default="", description="校准宽限期持证复核员证书号（有效期内留空）")] = "",
    ) -> ProductionCompleteResult:
        """工单完工并强制生成质量检验批：快照锁定 GB/T 2828.1 抽样方案，未放行严禁成品入库。"""
        mo = tx.require(PpProductionOrder, order_id)
        if mo.status != "MO_IN_PRODUCTION":
            raise InvariantError("仅车间生产中工单可办理完工报检", code="COMPLETE_STAGE_INVALID")
        cq = _q2(completed_qty)
        if cq <= _ZERO:
            raise InvariantError("完工报检数量必须大于零", code="COMPLETED_QTY_INVALID")
        if mo.issued_material_cost <= _ZERO or (mo.reported_labor_cost + mo.reported_overhead_cost) <= _ZERO:
            raise InvariantError("工单尚未完成领料投产与工序报工，严禁提前完工", code="INCOMPLETE_EXECUTION_BEFORE_COMPLETE")
        pol = tx.require(PpPolicy, mo.policy_id)
        sample_size, ac, re = _derive_gbt2828_sampling(cq, pol.default_inspection_level, pol.default_aql)
        mo.completed_qty = _q2(mo.completed_qty + cq)
        mo.status = "MO_PENDING_INSPECTION"
        mo.order_status_label = "已完工待检"
        lab_st = "LOT_LAB_PENDING" if requires_lab_report else "LOT_LAB_EXEMPT"
        lot = QmInspectionLot(
            lot_title=f"批次 {mo.batch_no}",
            lot_status_label="待派发检验",
            order_id=mo.id,
            material_id=mo.material_id,
            policy_id=pol.id,
            batch_no=mo.batch_no,
            lot_qty=cq,
            locked_aql=pol.default_aql,
            locked_inspection_level=pol.default_inspection_level,
            locked_sample_size=sample_size,
            locked_ac=ac,
            locked_re=re,
            device_code=device_code.strip() or "CMM-三坐标-01",
            device_calibrated_until=_as_utc(device_calibrated_until),
            grace_reviewer_cert_no=grace_reviewer_cert_no.strip(),
            requires_lab_report=requires_lab_report,
            lab_report_status=lab_st,
            lab_report_signed=False,
            status="LOT_PENDING",
        )
        tx.add(lot)
        return ProductionCompleteResult(
            order_id=mo.id,
            lot_id=lot.id,
            locked_aql=str(lot.locked_aql),
            locked_sample_size=lot.locked_sample_size,
            locked_ac=lot.locked_ac,
            locked_re=lot.locked_re,
            lab_report_status=lot.lab_report_status,
            status=mo.status,
        )

    @op(readonly=False, roles=("ShopfloorSupervisorRole", "admin"))
    def finish_reopened_cost_adjustment(
        self,
        tx: TxContext,
        *,
        order_id: Annotated[Ref.where(PpProductionOrder, status="MO_IN_PRODUCTION"), field(description="已完成补录的重开工单")],
    ) -> OrderStatusResult:
        """重开工单成本补录完结：仅对已有全量终态质检批且无新增产出的重开工单开放重新结算。"""
        mo = tx.require(PpProductionOrder, order_id)
        if mo.status != "MO_IN_PRODUCTION":
            raise InvariantError("仅生产中工单可完结重开补录", code="REOPEN_FINISH_STAGE_INVALID")
        lots = tx.query(QmInspectionLot, order_id=mo.id)
        if not lots or mo.completed_qty <= _ZERO:
            raise InvariantError("新工单严禁跳过强制质量检验批直接进入质检已判定状态", code="QUALITY_INSPECTION_CANNOT_SKIP")
        if any(l.status not in ("LOT_RELEASED", "LOT_PARTIAL_RELEASED", "LOT_REJECTED") for l in lots):
            raise InvariantError("存在尚未完成终态判定的质量检验批，禁止跳过检验", code="QUALITY_LOT_UNFINISHED")
        if _q2(sum((l.lot_qty for l in lots), _ZERO)) != _q2(mo.completed_qty):
            raise InvariantError("完工数量与已检批总量不符，请先发起质量检验", code="QUALITY_LOT_QTY_MISMATCH")
        mo.status = "MO_INSPECTED"
        mo.order_status_label = "质检已判定"
        return OrderStatusResult(order_id=mo.id, status=mo.status)

    # ---- 8.4 独立质检官派发、实验室委托与让步特采分级审批 ----
    @op(readonly=False, roles=("QualityCoordinatorRole", "admin"))
    def dispatch_inspection_lot(
        self,
        tx: TxContext,
        *,
        lot_id: Annotated[Ref.where(QmInspectionLot, status="LOT_PENDING"), field(description="待派发质量检验批")],
        inspector_actor_id: Annotated[
            str,
            field(
                default="organ:inspector_lin",
                choices=_INSPECTOR_CHOICES,
                choice_labels=_INSPECTOR_CHOICE_LABELS,
                description="定向指派独立质检官（本人实名收件箱）",
            ),
        ] = "organ:inspector_lin",
    ) -> InspectionDispatchResult:
        """派发检验批至独立质检官：派发质量检验批至独立质检官实名终端，协调员本人无放行权。"""
        lot = tx.require(QmInspectionLot, lot_id)
        if lot.status != "LOT_PENDING":
            raise InvariantError("仅待派发状态的检验批可以初次派发", code="LOT_NOT_PENDING")
        assignee = inspector_actor_id.strip()
        if not assignee:
            raise InvariantError("必须指定独立质检官本人终端账号，严禁无主广播", code="INSPECTOR_ASSIGNEE_REQUIRED")
        lot.assigned_inspector_id = assignee
        lot.dispatched_at = _as_utc(tx.now)
        lot.status = "LOT_IN_INSPECTION"
        lot.lot_status_label = "独立检验中"
        wi = QmInspectionWorkItem(
            item_id=tx.generate_id(QmInspectionWorkItem),
            lot_label=f"{lot.id}·{_short_actor_name(assignee)}",
            batch_title=f"{lot.batch_no}·独立检验中",
            lot_id=lot.id,
            order_id=lot.order_id,
            inspector_id=assignee,
            from_role=tx.actor.role,
            reply_role="ComplianceQualityRole",
            to_target="IndependentInspectorTerminal",
            assignee_actor_id=assignee,
            operation="judge_inspection_lot",
            summary=f"【独立质检判定】检验批 {lot.id}（批次 {lot.batch_no}，批量 {lot.lot_qty}，抽样 {lot.locked_sample_size}，Ac={lot.locked_ac}/Re={lot.locked_re}）",
            payload={
                "检验批编号": lot.id,
                "生产工单编号": lot.order_id,
                "产品批次号": lot.batch_no,
                "报检批量": str(lot.lot_qty),
                "锁定AQL": str(lot.locked_aql),
                "锁定检验水平": lot.locked_inspection_level,
                "锁定样本量": lot.locked_sample_size,
                "接收数Ac": lot.locked_ac,
                "拒收数Re": lot.locked_re,
            },
        )
        tx.add(wi)
        return InspectionDispatchResult(
            lot_id=lot.id,
            work_item_id=wi.item_id,
            assigned_inspector_id=assignee,
            status=lot.status,
        )

    @op(readonly=False, roles=("QualityCoordinatorRole", "admin"))
    def reassign_timeout_inspector(
        self,
        tx: TxContext,
        *,
        lot_id: Annotated[Ref.where(QmInspectionLot, status="LOT_IN_INSPECTION"), field(description="超期未判定的检验批")],
        backup_inspector_actor_id: Annotated[
            str,
            field(
                default="organ:inspector_xu",
                choices=_INSPECTOR_CHOICES,
                choice_labels=_INSPECTOR_CHOICE_LABELS,
                description="备用独立质检官（本人实名收件箱）",
            ),
        ] = "organ:inspector_xu",
        reason: Annotated[str, field(default="原质检官超过法定 48 小时未提交判定，依法改派备用独立质检官", description="超期改派原因")] = "原质检官超过法定 48 小时未提交判定，依法改派备用独立质检官",
    ) -> InspectorReassignResult:
        """独立质检官超期改派：严守政策 48 小时改派时限，超时前禁改派且协调员严禁代判放行。"""
        lot = tx.require(QmInspectionLot, lot_id)
        if lot.status != "LOT_IN_INSPECTION":
            raise InvariantError("仅独立检验中状态的检验批可触发超期改派", code="LOT_NOT_IN_INSPECTION")
        pol = tx.require(PpPolicy, lot.policy_id)
        if lot.dispatched_at is None:
            raise InvariantError("缺少检验批派发时间戳", code="LOT_DISPATCH_TIME_MISSING")
        elapsed = _as_utc(tx.now) - _as_utc(lot.dispatched_at)
        if elapsed < timedelta(hours=pol.inspector_sla_hours):
            raise InvariantError(
                f"距上次派发尚未满政策规定的 {pol.inspector_sla_hours} 小时改派时限，暂不可改派",
                code="INSPECTOR_SLA_NOT_EXPIRED",
            )
        backup = backup_inspector_actor_id.strip()
        if not backup or backup == lot.assigned_inspector_id:
            raise InvariantError("备用质检官账号不能为空且不得与原超期质检官相同", code="BACKUP_INSPECTOR_INVALID")
        for old_wi in tx.query(QmInspectionWorkItem, lot_id=lot.id):
            if old_wi.status in ("OPEN", "IN_PROGRESS"):
                old_wi.status = "REJECTED"
                old_wi.resolution = f"已超期作废改派：{reason.strip()}"
                old_wi.batch_title = f"{lot.batch_no}·已改派作废"
        lot.assigned_inspector_id = backup
        lot.dispatched_at = _as_utc(tx.now)
        new_wi = QmInspectionWorkItem(
            item_id=tx.generate_id(QmInspectionWorkItem),
            lot_label=f"{lot.id}·{_short_actor_name(backup)}",
            batch_title=f"{lot.batch_no}·独立检验中",
            lot_id=lot.id,
            order_id=lot.order_id,
            inspector_id=backup,
            from_role=tx.actor.role,
            reply_role="ComplianceQualityRole",
            to_target="IndependentInspectorTerminal",
            assignee_actor_id=backup,
            operation="judge_inspection_lot",
            summary=f"【超期改派质检】检验批 {lot.id}（批次 {lot.batch_no}，批量 {lot.lot_qty}）",
            payload={
                "检验批编号": lot.id,
                "生产工单编号": lot.order_id,
                "产品批次号": lot.batch_no,
                "报检批量": str(lot.lot_qty),
                "改派原因": reason.strip(),
            },
        )
        tx.add(new_wi)
        return InspectorReassignResult(
            lot_id=lot.id,
            new_work_item_id=new_wi.item_id,
            assigned_inspector_id=backup,
        )

    @op(readonly=False, roles=("QualityCoordinatorRole", "admin"))
    def create_lab_order(
        self,
        tx: TxContext,
        *,
        lot_id: Annotated[Ref[QmInspectionLot], field(description="关联质量检验批")],
        lab_name: Annotated[str, field(default="国家精密机电检测中心", description="外部检测实验室名称")] = "国家精密机电检测中心",
        test_items: Annotated[str, field(default="耐压绝缘、尺寸精度与金相组织检测", description="委托检测项目")] = "耐压绝缘、尺寸精度与金相组织检测",
        lab_signer_actor_id: Annotated[
            str,
            field(
                default="organ:lab_song",
                choices=_LAB_SIGNER_CHOICES,
                choice_labels=_LAB_SIGNER_CHOICE_LABELS,
                description="定向指派实验室报告签署人（本人实名收件箱）",
            ),
        ] = "organ:lab_song",
    ) -> LabOrderCreateResult:
        """下发外部实验室检测委托：下发外部实验室检测委托单并同步投递签署待办至授权签署人实名终端。"""
        lot = tx.require(QmInspectionLot, lot_id)
        if lot.status not in ("LOT_PENDING", "LOT_IN_INSPECTION", "LOT_DISPUTED"):
            raise InvariantError("仅未终态放行或拒收的检验批可下发实验室检测委托", code="LAB_ORDER_LOT_TERMINAL")
        signer = lab_signer_actor_id.strip()
        if not signer:
            raise InvariantError("必须指定实验室报告授权签署人账号", code="LAB_SIGNER_REQUIRED")
        mat = tx.require(PpMaterialSpec, lot.material_id)
        lab = QmLabOrder(
            lot_batch_label=f"{lot.id}·{lot.batch_no}",
            lab_status_label="检测中待签署",
            lot_id=lot.id,
            lab_name=lab_name.strip() or "国家精密机电检测中心",
            test_items=test_items.strip() or "关键质量指标检测",
            assigned_signer_id=signer,
            dispatched_at=_as_utc(tx.now),
            status="LAB_DISPATCHED",
        )
        tx.add(lab)
        lot.requires_lab_report = True
        lot.lab_report_status = "LOT_LAB_PENDING"
        lot.lab_report_signed = False
        tx.emit_service_call(
            LimsLabApi,
            "submit_lab_order",
            params={
                "lab_order_id": lab.id,
                "lot_id": lot.id,
                "batch_no": lot.batch_no,
                "material_code": mat.material_code,
                "lab_name": lab.lab_name,
                "test_items": lab.test_items,
                "idem_key": f"lims-{lab.id}",
            },
            idempotency_key=f"lims-{lab.id}",
            dead_letter_role="ComplianceQualityRole",
        )
        lwi = QmLabSignWorkItem(
            item_id=tx.generate_id(QmLabSignWorkItem),
            lab_label=f"{lot.id}/{lab.id}",
            batch_title=f"{lot.batch_no}·待签署",
            lab_order_id=lab.id,
            lot_id=lot.id,
            signer_id=signer,
            from_role=tx.actor.role,
            reply_role="ComplianceQualityRole",
            to_target="LabSignerTerminal",
            assignee_actor_id=signer,
            operation="sign_lab_report",
            summary=f"【外部实验室签署】委托单 {lab.id} · 检验批 {lot.id}（批次 {lot.batch_no}）",
            payload={
                "委托单编号": lab.id,
                "检验批编号": lot.id,
                "产品批次号": lot.batch_no,
                "检测机构": lab.lab_name,
                "检测项目": lab.test_items,
            },
        )
        tx.add(lwi)
        return LabOrderCreateResult(lab_order_id=lab.id, work_item_id=lwi.item_id, status=lab.status)

    @op(readonly=False, roles=("QualityCoordinatorRole", "admin"))
    def resend_lab_order(
        self,
        tx: TxContext,
        *,
        lab_order_id: Annotated[Ref.where(QmLabOrder, status="LAB_DISPATCHED"), field(description="待签署的外部实验室委托单")],
    ) -> LabOrderResendResult:
        """外部实验室委托单幂等追催重发：在升级作废前仅对同一委托单做幂等重发。"""
        lab = tx.require(QmLabOrder, lab_order_id)
        if lab.status != "LAB_DISPATCHED":
            raise InvariantError("仅检测中待签署的实验室委托单可追催重发", code="LAB_ORDER_NOT_DISPATCHED")
        lot = tx.require(QmInspectionLot, lab.lot_id)
        mat = tx.require(PpMaterialSpec, lot.material_id)
        lab.resend_count += 1
        tx.emit_service_call(
            LimsLabApi,
            "submit_lab_order",
            params={
                "lab_order_id": lab.id,
                "lot_id": lot.id,
                "batch_no": lot.batch_no,
                "material_code": mat.material_code,
                "lab_name": lab.lab_name,
                "test_items": lab.test_items,
                "idem_key": f"lims-{lab.id}",
            },
            idempotency_key=f"lims-{lab.id}-resend-{lab.resend_count}",
            dead_letter_role="ComplianceQualityRole",
        )
        return LabOrderResendResult(lab_order_id=lab.id, resend_count=lab.resend_count)

    @op(readonly=False, roles=("ComplianceQualityRole", "admin"))
    def escalate_and_cancel_lab_order(
        self,
        tx: TxContext,
        *,
        lab_order_id: Annotated[Ref.where(QmLabOrder, status="LAB_DISPATCHED"), field(description="超期未回传签署件的实验室委托单")],
        reason: Annotated[str, field(default="超过政策 96 小时未回传人工签署报告，依法升级作废改派", description="升级作废原因")] = "超过政策 96 小时未回传人工签署报告，依法升级作废改派",
    ) -> LabOrderEscalateResult:
        """超期升级作废实验室委托：超过 96 小时未回传签署报告时由合规官升级作废原委托单并立案预警。"""
        lab = tx.require(QmLabOrder, lab_order_id)
        if lab.status != "LAB_DISPATCHED":
            raise InvariantError("仅检测中待签署的委托单可升级作废", code="LAB_ORDER_NOT_DISPATCHED")
        lot = tx.require(QmInspectionLot, lab.lot_id)
        pol = tx.require(PpPolicy, lot.policy_id)
        if lab.dispatched_at is None:
            raise InvariantError("缺少实验室委托单下发时间", code="LAB_DISPATCH_TIME_MISSING")
        elapsed = _as_utc(tx.now) - _as_utc(lab.dispatched_at)
        if elapsed < timedelta(hours=pol.lab_escalation_hours):
            raise InvariantError(
                f"距委托下发未满政策规定的 {pol.lab_escalation_hours} 小时升级时限，请先通过幂等重发追催",
                code="LAB_ESCALATION_TOO_EARLY",
            )
        lab.status = "LAB_CANCELLED"
        lab.lab_status_label = "已超期作废"
        for lwi in tx.query(QmLabSignWorkItem, lab_order_id=lab.id):
            if lwi.status in ("OPEN", "IN_PROGRESS"):
                lwi.status = "REJECTED"
                lwi.resolution = f"超期升级作废：{reason.strip()}"
                lwi.batch_title = f"{lot.batch_no}·已超期作废"
        tx.emit_service_call(
            LimsLabApi,
            "cancel_lab_order",
            params={
                "lab_order_id": lab.id,
                "lot_id": lot.id,
                "reason": reason.strip(),
                "idem_key": f"lims-cancel-{lab.id}",
            },
            idempotency_key=f"lims-cancel-{lab.id}",
            dead_letter_role="ComplianceQualityRole",
        )
        alert = QmComplianceAlertWorkItem(
            item_id=tx.generate_id(QmComplianceAlertWorkItem),
            alert_title=f"{lot.order_id}·实验室超期升级",
            alert_status_label="待合规复核",
            order_id=lot.order_id,
            alert_type="LAB_ESCALATION",
            detail_note=f"外部实验室委托单 {lab.id} 超过 {pol.lab_escalation_hours} 小时未回传签署报告已作废，请改派备用实验室",
            from_role=tx.actor.role,
            reply_role="ComplianceQualityRole",
            to_target="ComplianceQualityRole",
            operation="review_compliance_alert",
            summary=f"【实验室超期升级】{lab.id} · 检验批 {lot.id} 已作废原单",
            payload={"委托单编号": lab.id, "检验批编号": lot.id, "升级原因": reason.strip()},
        )
        tx.add(alert)
        return LabOrderEscalateResult(lab_order_id=lab.id, status=lab.status, alert_work_item_id=alert.item_id)

    @op(readonly=False, roles=("ComplianceQualityRole", "admin"))
    def apply_lab_report_receipt(
        self,
        tx: TxContext,
        *,
        item_id: Annotated[Ref[QmLabSignWorkItem], field(description="已办结的实验室签署待办")],
    ) -> LabReceiptApplyResult:
        """核销外部实验室报告回执：核销外部实验室授权签署人返回的正式检测报告回执并写回检验批前置状态。"""
        wi = tx.require(QmLabSignWorkItem, item_id)
        if wi.status not in ("COMPLETED", "REJECTED"):
            raise InvariantError("实验室签署待办尚未办结，无法核销", code="LAB_WORKITEM_NOT_COMPLETED")
        lab = tx.require(QmLabOrder, wi.lab_order_id)
        lot = tx.require(QmInspectionLot, lab.lot_id)
        if lab.status != "LAB_DISPATCHED":
            return LabReceiptApplyResult(
                lab_order_id=lab.id,
                lot_id=lot.id,
                status=lab.status,
                lab_report_status=lot.lab_report_status,
                lab_report_signed=lot.lab_report_signed,
            )
        res = wi.result_payload if isinstance(wi.result_payload, dict) else {}
        sig = str(res.get("signer_signature") or "").strip()
        passed = bool(res.get("passed", False)) and wi.status == "COMPLETED"
        summary = str(res.get("measurement_summary") or wi.resolution or "").strip()
        if wi.status == "REJECTED" or not sig:
            lab.status = "LAB_SIGNED_FAILED"
            lab.lab_status_label = "已签署不合格"
            lab.measurement_summary = summary or "缺少授权签字人有效电子签名或实验室拒签"
            lot.lab_report_status = "LOT_LAB_FAILED"
            lot.lab_report_signed = False
            wi.batch_title = f"{lot.batch_no}·已签署不合格"
        elif passed:
            lab.status = "LAB_SIGNED_PASSED"
            lab.lab_status_label = "已签署合格"
            lab.signed_by = sig
            lab.measurement_summary = summary or "实验室签署合格"
            lot.lab_report_status = "LOT_LAB_PASSED"
            lot.lab_report_signed = True
            wi.batch_title = f"{lot.batch_no}·已签署合格"
        else:
            lab.status = "LAB_SIGNED_FAILED"
            lab.lab_status_label = "已签署不合格"
            lab.signed_by = sig
            lab.measurement_summary = summary or "实验室检测不合格"
            lot.lab_report_status = "LOT_LAB_FAILED"
            lot.lab_report_signed = False
            wi.batch_title = f"{lot.batch_no}·已签署不合格"
        return LabReceiptApplyResult(
            lab_order_id=lab.id,
            lot_id=lot.id,
            status=lab.status,
            lab_report_status=lot.lab_report_status,
            lab_report_signed=lot.lab_report_signed,
        )

    @op(readonly=False, roles=("ComplianceQualityRole", "admin"))
    def apply_inspection_verdict(
        self,
        tx: TxContext,
        *,
        item_id: Annotated[Ref[QmInspectionWorkItem], field(description="已办结的独立质检官判定待办")],
    ) -> InspectionVerdictResult | InspectionDisputeResult:
        """核销独立质检官判定回执：强校验回避声明、电子签名、设备校准、实验室报告与拆分数量守恒。"""
        wi = tx.require(QmInspectionWorkItem, item_id)
        if wi.status not in ("COMPLETED", "REJECTED"):
            raise InvariantError("质检判定待办尚未办结，无法核销", code="INSPECTION_WORKITEM_NOT_COMPLETED")
        lot = tx.require(QmInspectionLot, wi.lot_id)
        mo = tx.require(PpProductionOrder, lot.order_id)
        if lot.status != "LOT_IN_INSPECTION":
            return InspectionVerdictResult(
                lot_id=lot.id,
                batch_no=lot.batch_no,
                status=lot.status,
                release_qty=str(lot.release_qty),
                concession_qty=str(lot.concession_qty),
                scrap_qty=str(lot.scrap_qty),
                order_status=PpProductionOrder.__state_labels__.get(mo.status, mo.status),
            )
        pol = tx.require(PpPolicy, lot.policy_id)
        res = wi.result_payload if isinstance(wi.result_payload, dict) else {}

        def _mark_disputed(reason_msg: str) -> InspectionDisputeResult:
            lot.status = "LOT_DISPUTED"
            lot.lot_status_label = "争议冻结待改派"
            lot.conflict_free_declared = False
            lot.conclusion = reason_msg
            wi.batch_title = f"{lot.batch_no}·争议冻结待改派"
            alert = QmComplianceAlertWorkItem(
                item_id=tx.generate_id(QmComplianceAlertWorkItem),
                alert_title=f"{mo.id}·质检判定争议冻结",
                alert_status_label="待合规复核",
                order_id=mo.id,
                alert_type="QUALITY_DISPUTE",
                detail_note=f"检验批 {lot.id}（批次 {lot.batch_no}）判定触发红线冻结为争议态：{reason_msg}",
                from_role=tx.actor.role,
                reply_role="ComplianceQualityRole",
                to_target="ComplianceQualityRole",
                operation="review_compliance_alert",
                summary=f"【质检争议冻结】{lot.id} · {reason_msg[:36]}",
                payload={"检验批编号": lot.id, "生产工单编号": mo.id, "冻结原因": reason_msg},
            )
            tx.add(alert)
            return InspectionDisputeResult(
                lot_id=lot.id,
                batch_no=lot.batch_no,
                status=lot.status,
                dispute_reason=reason_msg,
                alert_work_item_id=alert.item_id,
            )

        # 1) 利益冲突 / 拒签拦截
        conflict_free = bool(res.get("conflict_free_declared", False))
        relation_hit = bool(res.get("relation_hit", False))
        if wi.status == "REJECTED" or relation_hit or not conflict_free:
            return _mark_disputed("独立质检官申报存在利益关联或未签署回避声明，已冻结待改派")

        # 2) 电子签名必填校验
        sig = str(res.get("electronic_signature") or "").strip()
        if not sig:
            return _mark_disputed("缺少独立质检官有效电子签名凭证，判定无效并已冻结")

        # 3) 拆分数量守恒校验 (X + Y + Z == N)
        rel_qty = _q2(res.get("release_qty", 0))
        conc_qty = _q2(res.get("concession_qty", 0))
        scr_qty = _q2(res.get("scrap_qty", 0))
        if rel_qty < _ZERO or conc_qty < _ZERO or scr_qty < _ZERO or _q2(rel_qty + conc_qty + scr_qty) != _q2(lot.lot_qty):
            return _mark_disputed(
                f"拆分判定数量不守恒（放行 {rel_qty} + 特采 {conc_qty} + 报废 {scr_qty} ≠ 批量 {lot.lot_qty}），已冻结"
            )

        # 4) 放行或特采前置：外部实验室签署报告 & 测量设备校准有效期校验
        if (rel_qty > _ZERO or conc_qty > _ZERO):
            if lot.requires_lab_report and not lot.lab_report_signed:
                return _mark_disputed("尚未取得外部实验室人工签署合格报告，严禁提前放行或特采")
            cal_ok, _, cal_msg = _check_calibration_validity(
                tx.now, lot.device_calibrated_until, pol.calibration_grace_days, lot.grace_reviewer_cert_no
            )
            if not cal_ok:
                return _mark_disputed(cal_msg)

        # 5) 写入不可逆判定结果与脱敏资质哈希
        lot.release_qty = rel_qty
        lot.concession_qty = conc_qty
        lot.scrap_qty = scr_qty
        lot.concession_restriction = str(res.get("concession_restriction") or "").strip()
        lot.inspector_signature = sig
        lot.inspector_cert_hash = _hash_inspector_cert(wi.inspector_id, sig)
        lot.inspector_pii_vault = f"PII::{wi.inspector_id}::SIG={sig}::TS={_as_utc(tx.now).isoformat()}"
        lot.conflict_free_declared = True
        lot.conclusion = str(res.get("conclusion") or wi.resolution or "独立质检判定完成").strip()

        if conc_qty > _ZERO:
            lot.status = "LOT_CONCESSION_PENDING"
            lot.lot_status_label = "特采分级审批中"
            lot.concession_approved = False
        elif rel_qty == lot.lot_qty:
            lot.status = "LOT_RELEASED"
            lot.lot_status_label = "全批合格放行"
            mo.status = "MO_INSPECTED"
            mo.order_status_label = "质检已判定"
        elif scr_qty == lot.lot_qty:
            lot.status = "LOT_REJECTED"
            lot.lot_status_label = "全批拒收报废"
            mo.status = "MO_INSPECTED"
            mo.order_status_label = "质检已判定"
        else:
            lot.status = "LOT_PARTIAL_RELEASED"
            lot.lot_status_label = "拆分放行生效"
            mo.status = "MO_INSPECTED"
            mo.order_status_label = "质检已判定"

        wi.batch_title = f"{lot.batch_no}·{lot.lot_status_label}"

        return InspectionVerdictResult(
            lot_id=lot.id,
            batch_no=lot.batch_no,
            status=lot.status,
            release_qty=str(lot.release_qty),
            concession_qty=str(lot.concession_qty),
            scrap_qty=str(lot.scrap_qty),
            order_status=PpProductionOrder.__state_labels__.get(mo.status, mo.status),
        )

    @op(readonly=False, roles=("ComplianceQualityRole", "admin"))
    def resolve_disputed_lot(
        self,
        tx: TxContext,
        *,
        lot_id: Annotated[Ref.where(QmInspectionLot, status="LOT_DISPUTED"), field(description="争议冻结中的检验批")],
        new_inspector_actor_id: Annotated[
            str,
            field(
                default="organ:inspector_xu",
                choices=_INSPECTOR_CHOICES,
                choice_labels=_INSPECTOR_CHOICE_LABELS,
                description="重新指派的无关联独立质检官（本人实名收件箱）",
            ),
        ] = "organ:inspector_xu",
        grace_reviewer_cert_no: Annotated[str, field(default="", description="宽限期持证复核员证书号（按需补录）")] = "",
        note: Annotated[str, field(default="已完成合规核查并改派独立质检官重新检验", description="解冻改派说明")] = "已完成合规核查并改派独立质检官重新检验",
    ) -> DisputedLotResolveResult:
        """解冻争议检验批并改派重检：由合规官解冻争议检验批并改派新独立质检官重新检验，合规官本人严禁直接放行。"""
        lot = tx.require(QmInspectionLot, lot_id)
        if lot.status != "LOT_DISPUTED":
            raise InvariantError("仅争议冻结状态的检验批可解冻改派", code="LOT_NOT_DISPUTED")
        new_exp = new_inspector_actor_id.strip()
        if not new_exp:
            raise InvariantError("必须指定新的独立质检官终端账号", code="INSPECTOR_ASSIGNEE_REQUIRED")
        if grace_reviewer_cert_no.strip():
            lot.grace_reviewer_cert_no = grace_reviewer_cert_no.strip()
        for old_wi in tx.query(QmInspectionWorkItem, lot_id=lot.id):
            if old_wi.status in ("OPEN", "IN_PROGRESS"):
                old_wi.status = "REJECTED"
                old_wi.resolution = f"争议解冻改派作废：{note.strip()}"
                old_wi.batch_title = f"{lot.batch_no}·已改派作废"
        lot.assigned_inspector_id = new_exp
        lot.dispatched_at = _as_utc(tx.now)
        lot.status = "LOT_IN_INSPECTION"
        lot.lot_status_label = "独立检验中"
        wi = QmInspectionWorkItem(
            item_id=tx.generate_id(QmInspectionWorkItem),
            lot_label=f"{lot.id}·{_short_actor_name(new_exp)}",
            batch_title=f"{lot.batch_no}·独立检验中",
            lot_id=lot.id,
            order_id=lot.order_id,
            inspector_id=new_exp,
            from_role=tx.actor.role,
            reply_role="ComplianceQualityRole",
            to_target="IndependentInspectorTerminal",
            assignee_actor_id=new_exp,
            operation="judge_inspection_lot",
            summary=f"【争议改派重检】检验批 {lot.id}（批次 {lot.batch_no}，批量 {lot.lot_qty}）",
            payload={"检验批编号": lot.id, "生产工单编号": lot.order_id, "改派说明": note.strip()},
        )
        tx.add(wi)
        return DisputedLotResolveResult(
            lot_id=lot.id,
            work_item_id=wi.item_id,
            assigned_inspector_id=new_exp,
            status=lot.status,
        )

    @op(readonly=False, roles=("QualityCoordinatorRole", "admin"))
    def create_concession_request(
        self,
        tx: TxContext,
        *,
        lot_id: Annotated[Ref.where(QmInspectionLot, status="LOT_CONCESSION_PENDING"), field(description="待审批让步特采的检验批")],
        batch_std_cost: Annotated[Decimal, field(description="特采批次标准成本/元（必填且大于零）")],
        rework_sorting_cost: Annotated[Decimal, field(default=_ZERO, description="返工与挑选工时成本/元")] = _ZERO,
        downgrade_loss: Annotated[Decimal, field(default=_ZERO, description="降级与折价损失/元")] = _ZERO,
        characteristic_class: Annotated[
            str,
            field(
                default="CHAR_GENERAL",
                choices=("CHAR_GENERAL", "CHAR_SC", "CHAR_CC"),
                choice_labels={"CHAR_GENERAL": "一般特性", "CHAR_SC": "重要特性（SC）", "CHAR_CC": "关键特性（CC）"},
                description="涉及质量特性等级",
            ),
        ] = "CHAR_GENERAL",
        restriction_customer: Annotated[str, field(description="限定允许发货客户名称")],
        restriction_scope: Annotated[str, field(description="限定用途与有效期限说明")],
    ) -> ConcessionCreateResult:
        """发起让步特采分级授权单：按标准成本+返工+降级损失合计与特性等级自动判定法定授权级别。"""
        lot = tx.require(QmInspectionLot, lot_id)
        if lot.status != "LOT_CONCESSION_PENDING" or lot.concession_qty <= _ZERO:
            raise InvariantError("仅处于特采分级审批中的检验批可发起让步特采申请", code="CONCESSION_LOT_INVALID")
        if tx.query(QmConcessionRequest, lot_id=lot.id, status="CNC_PENDING"):
            raise InvariantError("该检验批已存在待审批的让步特采申请，请勿重复提交", code="DUPLICATE_CONCESSION_REQUEST")
        bsc = _q2(batch_std_cost)
        rwc = _q2(rework_sorting_cost)
        dgl = _q2(downgrade_loss)
        if bsc <= _ZERO or rwc < _ZERO or dgl < _ZERO:
            raise InvariantError("批次标准成本必须大于零（严禁仅填报返工费用化整规避），且返工与折价损失不得为负", code="CONCESSION_COST_UNDERREPORTED")
        cust = restriction_customer.strip()
        scope = restriction_scope.strip()
        if not cust or not scope:
            raise InvariantError("让步特采必须明确限定客户名称与受限用途期限", code="CONCESSION_RESTRICTION_REQUIRED")
        total = _q2(bsc + rwc + dgl)
        pol = tx.require(PpPolicy, lot.policy_id)
        if characteristic_class in ("CHAR_CC", "CHAR_SC") or total > pol.concession_tier2_limit:
            tier = "TIER3_EXTERNAL"
        elif total > pol.concession_tier1_limit:
            tier = "TIER2_JOINT"
        else:
            tier = "TIER1_QA"
        req = QmConcessionRequest(
            concession_title=f"{lot.id}·{lot.batch_no}",
            concession_status_label="待分级审批",
            lot_id=lot.id,
            order_id=lot.order_id,
            concession_qty=lot.concession_qty,
            batch_std_cost=bsc,
            rework_sorting_cost=rwc,
            downgrade_loss=dgl,
            total_impact_amount=total,
            characteristic_class=characteristic_class,
            required_tier=tier,
            restriction_customer=cust,
            restriction_scope=scope,
            status="CNC_PENDING",
        )
        tx.add(req)
        return ConcessionCreateResult(
            concession_id=req.id,
            total_impact_amount=str(total),
            required_tier=tier,
            status=req.status,
        )

    @op(readonly=False, roles=("CostAccountantRole", "admin"))
    def approve_concession_cost(
        self,
        tx: TxContext,
        *,
        concession_id: Annotated[Ref.where(QmConcessionRequest, status="CNC_PENDING"), field(description="待联签让步特采申请单")],
    ) -> ConcessionCostSignResult:
        """二级让步特采成本会计联签：确认成本及损失金额核算无误并留存实名联签。"""
        req = tx.require(QmConcessionRequest, concession_id)
        if req.status != "CNC_PENDING":
            raise InvariantError("该特采申请已办结", code="CONCESSION_NOT_PENDING")
        req.cost_approved_by = tx.actor.actor_id
        return ConcessionCostSignResult(concession_id=req.id, cost_approved_by=req.cost_approved_by)

    @op(readonly=False, roles=("PlannerRole", "admin"))
    def approve_concession_planner(
        self,
        tx: TxContext,
        *,
        concession_id: Annotated[Ref.where(QmConcessionRequest, status="CNC_PENDING"), field(description="待联签让步特采申请单")],
    ) -> ConcessionPlannerSignResult:
        """二级让步特采生产计划联签：确认交付影响评估无误并留存实名联签。"""
        req = tx.require(QmConcessionRequest, concession_id)
        if req.status != "CNC_PENDING":
            raise InvariantError("该特采申请已办结", code="CONCESSION_NOT_PENDING")
        req.planner_approved_by = tx.actor.actor_id
        return ConcessionPlannerSignResult(concession_id=req.id, planner_approved_by=req.planner_approved_by)

    @op(readonly=False, roles=("ComplianceQualityRole", "admin"))
    def approve_concession_qa(
        self,
        tx: TxContext,
        *,
        concession_id: Annotated[Ref.where(QmConcessionRequest, status="CNC_PENDING"), field(description="待终批让步特采申请单")],
        customer_permit_no: Annotated[str, field(default="", description="客户或监管书面许可编号（三级特采必填）")] = "",
        inspector_countersign: Annotated[str, field(default="", description="独立质检官复签凭证（三级特采必填）")] = "",
    ) -> ConcessionApproveResult:
        """质量合规终批让步特采：按法定档位强校验联签与客户书面许可，通过后解锁受限特采入库。"""
        req = tx.require(QmConcessionRequest, concession_id)
        if req.status != "CNC_PENDING":
            raise InvariantError("仅待审批状态的特采申请可终批", code="CONCESSION_NOT_PENDING")
        if req.required_tier == "TIER2_JOINT":
            if not req.cost_approved_by or not req.planner_approved_by:
                raise InvariantError(
                    "二级让步特采（超 5,000 元）必须先取得成本会计与生产计划负责人联签方可终批",
                    code="CONCESSION_JOINT_SIGN_REQUIRED",
                )
        elif req.required_tier == "TIER3_EXTERNAL":
            if not customer_permit_no.strip() or not inspector_countersign.strip():
                raise InvariantError(
                    "三级让步特采（超 50,000 元或涉及 CC/SC 关键特性）必须提供客户/监管书面许可号及独立质检官复签凭证",
                    code="CONCESSION_EXTERNAL_PERMIT_REQUIRED",
                )
            req.customer_permit_no = customer_permit_no.strip()
            req.inspector_countersign = inspector_countersign.strip()
        req.qa_approved_by = tx.actor.actor_id
        req.status = "CNC_APPROVED"
        req.concession_status_label = "已批准特采"
        lot = tx.require(QmInspectionLot, req.lot_id)
        lot.concession_approved = True
        lot.concession_restriction = f"限客户：{req.restriction_customer}；受限范围：{req.restriction_scope}"
        lot.status = "LOT_PARTIAL_RELEASED"
        lot.lot_status_label = "拆分放行生效"
        mo = tx.require(PpProductionOrder, req.order_id)
        if mo.status == "MO_PENDING_INSPECTION":
            mo.status = "MO_INSPECTED"
            mo.order_status_label = "质检已判定"
        return ConcessionApproveResult(
            concession_id=req.id,
            status=req.status,
            lot_status=lot.lot_status_label,
            order_status=PpProductionOrder.__state_labels__.get(mo.status, mo.status),
        )

    @op(readonly=False, roles=("ComplianceQualityRole", "admin"))
    def reject_concession(
        self,
        tx: TxContext,
        *,
        concession_id: Annotated[Ref.where(QmConcessionRequest, status="CNC_PENDING"), field(description="待驳回让步特采申请单")],
        reason: Annotated[str, field(default="不符合让步使用条件，转报废隔离处理", description="驳回原因")] = "不符合让步使用条件，转报废隔离处理",
    ) -> ConcessionRejectResult:
        """驳回让步特采申请：特采数量强制并入报废数量，严禁转为正常放行。"""
        req = tx.require(QmConcessionRequest, concession_id)
        if req.status != "CNC_PENDING":
            raise InvariantError("仅待审批状态的特采申请可驳回", code="CONCESSION_NOT_PENDING")
        req.qa_approved_by = tx.actor.actor_id
        req.status = "CNC_REJECTED"
        req.concession_status_label = "已驳回转报废"
        lot = tx.require(QmInspectionLot, req.lot_id)
        lot.scrap_qty = _q2(lot.scrap_qty + lot.concession_qty)
        lot.concession_qty = _ZERO
        lot.concession_approved = False
        if lot.release_qty > _ZERO:
            lot.status = "LOT_PARTIAL_RELEASED"
            lot.lot_status_label = "拆分放行生效"
        else:
            lot.status = "LOT_REJECTED"
            lot.lot_status_label = "全批拒收报废"
        mo = tx.require(PpProductionOrder, req.order_id)
        if mo.status == "MO_PENDING_INSPECTION":
            mo.status = "MO_INSPECTED"
            mo.order_status_label = "质检已判定"
        alert = QmComplianceAlertWorkItem(
            item_id=tx.generate_id(QmComplianceAlertWorkItem),
            alert_title=f"{mo.id}·特采驳回转报废",
            alert_status_label="待合规复核",
            order_id=mo.id,
            alert_type="CONCESSION_REJECTED_ALERT",
            detail_note=f"特采申请 {req.id} 已驳回并转报废：{reason.strip()}",
            from_role=tx.actor.role,
            reply_role="ComplianceQualityRole",
            to_target="ComplianceQualityRole",
            operation="review_compliance_alert",
            summary=f"【特采驳回转报废】{req.id} · 检验批 {lot.id}",
            payload={"特采单编号": req.id, "检验批编号": lot.id, "驳回原因": reason.strip()},
        )
        tx.add(alert)
        return ConcessionRejectResult(
            concession_id=req.id,
            status=req.status,
            lot_status=lot.lot_status_label,
            alert_work_item_id=alert.item_id,
        )

    # ---- 8.5 成品放行入库、报废隔离、0.00 守恒结算与红字冲销 ----
    @op(readonly=False, roles=("WarehouseSupervisorRole", "admin"))
    def post_finished_goods_receipt(
        self,
        tx: TxContext,
        *,
        lot_id: Annotated[Ref[QmInspectionLot], field(description="已放行或已批准特采的质量检验批")],
        qty: Annotated[Decimal, field(description="本次成品入库数量")],
        receipt_type: Annotated[
            str,
            field(
                default="RECEIPT_RELEASED",
                choices=("RECEIPT_RELEASED", "RECEIPT_CONCESSION"),
                choice_labels={"RECEIPT_RELEASED": "合格放行入库", "RECEIPT_CONCESSION": "让步特采受限入库"},
                description="入库类别",
            ),
        ] = "RECEIPT_RELEASED",
        target_customer: Annotated[str, field(default="", description="限定收货客户名称（让步特采入库必填）")] = "",
    ) -> GoodsReceiptResult:
        """办理成品放行与特采入库：凭独立质检官放行单或已批准特采单办理成品入库，未放行、拒收报废、缺签名或特采越界一律硬拦截。"""
        lot = tx.require(QmInspectionLot, lot_id)
        mo = tx.require(PpProductionOrder, lot.order_id)
        if mo.status in ("MO_SETTLED", "MO_CLOSED"):
            raise InvariantError("已结算或已关单工单严禁再次办理成品入库", code="SETTLED_ORDER_RECEIPT_FORBIDDEN")
        if lot.status not in ("LOT_RELEASED", "LOT_PARTIAL_RELEASED"):
            raise InvariantError(
                f"检验批 {lot.id} 当前状态为「{QmInspectionLot.__state_labels__.get(lot.status, lot.status)}」，未取得独立质检放行严禁入成品库",
                code="QUALITY_RELEASE_REQUIRED",
            )
        if not lot.conflict_free_declared or not lot.inspector_signature.strip():
            raise InvariantError("缺少独立质检官电子签名或利益回避声明，仓库拒单退回", code="INSPECTOR_SIGNATURE_OR_RECUSAL_MISSING")
        q = _q2(qty)
        if q <= _ZERO:
            raise InvariantError("入库数量必须大于零", code="RECEIPT_QTY_INVALID")

        existing_receipts = tx.query(PpGoodsReceipt, lot_id=lot.id)
        already_released = _q2(sum((r.received_qty for r in existing_receipts if r.receipt_type == "RECEIPT_RELEASED"), _ZERO))
        already_concession = _q2(sum((r.received_qty for r in existing_receipts if r.receipt_type == "RECEIPT_CONCESSION"), _ZERO))

        restriction_note = ""
        if receipt_type == "RECEIPT_RELEASED":
            if _q2(already_released + q) > _q2(lot.release_qty):
                raise InvariantError(
                    f"合格放行入库总量将超检验批放行数量上限 {lot.release_qty}（已入 {already_released}）",
                    code="RECEIPT_EXCEEDS_RELEASED_QTY",
                )
        else:
            if not lot.concession_approved or lot.concession_qty <= _ZERO:
                raise InvariantError("该检验批无已批准的让步特采额度，禁止特采入库", code="CONCESSION_NOT_APPROVED")
            if _q2(already_concession + q) > _q2(lot.concession_qty):
                raise InvariantError(
                    f"让步特采入库总量将超已批准特采上限 {lot.concession_qty}（已入 {already_concession}）",
                    code="RECEIPT_EXCEEDS_CONCESSION_QTY",
                )
            approved_reqs = [r for r in tx.query(QmConcessionRequest, lot_id=lot.id) if r.status == "CNC_APPROVED"]
            if not approved_reqs:
                raise InvariantError("缺少生效的让步特采审批单", code="CONCESSION_NOT_APPROVED")
            req_doc = approved_reqs[-1]
            tc = target_customer.strip()
            if not tc or tc != req_doc.restriction_customer:
                raise InvariantError(
                    f"让步特采严禁超出限定客户范围（仅限「{req_doc.restriction_customer}」，实际填报「{tc or '空'}」）",
                    code="CONCESSION_CUSTOMER_RESTRICTED",
                )
            restriction_note = f"特采单 {req_doc.id}｜限客户：{req_doc.restriction_customer}｜{req_doc.restriction_scope}"

        mat = tx.require(PpMaterialSpec, lot.material_id)
        std_cost = _q2(q * mat.standard_unit_cost)
        mat.on_hand_qty = _q2(mat.on_hand_qty + q)
        lot.received_into_stock_qty = _q2(lot.received_into_stock_qty + q)
        mo.received_good_qty = _q2(mo.received_good_qty + q)
        fgr = PpGoodsReceipt(
            order_id=mo.id,
            lot_id=lot.id,
            material_id=mat.id,
            batch_no=lot.batch_no,
            receipt_type=receipt_type,
            received_qty=q,
            standard_cost_amount=std_cost,
            target_customer=target_customer.strip(),
            restriction_note=restriction_note,
            posted_at=_as_utc(tx.now),
        )
        tx.add(fgr)
        tx.emit_service_call(
            PpWmsWarehouseApi,
            "receive_finished_goods",
            params={
                "receipt_id": fgr.id,
                "order_id": mo.id,
                "lot_id": lot.id,
                "material_code": mat.material_code,
                "batch_no": lot.batch_no,
                "qty": q,
                "standard_cost": std_cost,
                "receipt_type": receipt_type,
                "restriction_note": restriction_note,
                "idem_key": f"wms-fgr-{fgr.id}",
            },
            idempotency_key=f"wms-fgr-{fgr.id}",
            dead_letter_role="ComplianceQualityRole",
        )
        return GoodsReceiptResult(
            receipt_id=fgr.id,
            received_qty=str(q),
            standard_cost_amount=str(std_cost),
        )

    @op(readonly=False, roles=("WarehouseSupervisorRole", "admin"))
    def quarantine_scrap_stock(
        self,
        tx: TxContext,
        *,
        lot_id: Annotated[Ref[QmInspectionLot], field(description="含拒收报废数量的质量检验批")],
        scrap_qty: Annotated[Decimal, field(description="本次物理隔离报废数量")],
        scrap_loss_amount: Annotated[Decimal, field(description="核算废品损失金额/元")],
        quarantine_zone: Annotated[str, field(default="报废物理隔离区-Q01", description="物理隔离库位编号")] = "报废物理隔离区-Q01",
    ) -> ScrapQuarantineResult:
        """拒收报废品物理隔离入报废库：严禁混入良品库，记入废品损失台账并推送 WMS 隔离。"""
        lot = tx.require(QmInspectionLot, lot_id)
        if lot.status not in ("LOT_PARTIAL_RELEASED", "LOT_REJECTED"):
            raise InvariantError("仅已完成终态判定且含报废数量的检验批可执行报废隔离", code="SCRAP_LOT_STAGE_INVALID")
        sq = _q2(scrap_qty)
        sl = _q2(scrap_loss_amount)
        if sq <= _ZERO or sl < _ZERO:
            raise InvariantError("隔离报废数量须大于零且废品损失金额不得为负", code="SCRAP_PARAM_INVALID")
        remaining_scrap = _q2(lot.scrap_qty - lot.quarantined_scrap_qty)
        if sq > remaining_scrap:
            raise InvariantError(f"隔离数量 {sq} 超过待隔离报废数量上限 {remaining_scrap}", code="SCRAP_EXCEEDS_LOT_SCRAP")
        mo = tx.require(PpProductionOrder, lot.order_id)
        mat = tx.require(PpMaterialSpec, lot.material_id)
        lot.quarantined_scrap_qty = _q2(lot.quarantined_scrap_qty + sq)
        mo.scrapped_qty = _q2(mo.scrapped_qty + sq)
        zone = quarantine_zone.strip() or "报废物理隔离区-Q01"
        scr = PpScrapLoss(
            order_id=mo.id,
            lot_id=lot.id,
            material_id=mat.id,
            batch_no=lot.batch_no,
            scrap_qty=sq,
            scrap_loss_amount=sl,
            quarantine_zone=zone,
            posted_at=_as_utc(tx.now),
        )
        tx.add(scr)
        tx.emit_service_call(
            PpWmsWarehouseApi,
            "quarantine_scrap",
            params={
                "scrap_id": scr.id,
                "order_id": mo.id,
                "lot_id": lot.id,
                "material_code": mat.material_code,
                "batch_no": lot.batch_no,
                "scrap_qty": sq,
                "scrap_loss": sl,
                "quarantine_zone": zone,
                "idem_key": f"wms-scr-{scr.id}",
            },
            idempotency_key=f"wms-scr-{scr.id}",
            dead_letter_role="ComplianceQualityRole",
        )
        return ScrapQuarantineResult(scrap_id=scr.id, scrap_qty=str(sq), scrap_loss_amount=str(sl))

    @op(readonly=False, roles=("CostAccountantRole", "admin"))
    def settle_order_cost(
        self,
        tx: TxContext,
        *,
        order_id: Annotated[Ref.where(PpProductionOrder, status="MO_INSPECTED"), field(description="待成本结算的生产工单")],
        accounting_period: Annotated[str, field(default="2026-12", description="结算过账会计期间（YYYY-MM）")] = "2026-12",
        price_variance: Annotated[Decimal, field(default=_ZERO, description="材料价格差异/元（可正可负）")] = _ZERO,
        usage_variance: Annotated[Decimal, field(default=_ZERO, description="材料用量差异/元（可正可负）")] = _ZERO,
        efficiency_variance: Annotated[Decimal, field(default=_ZERO, description="人工及制费效率差异/元（可正可负）")] = _ZERO,
        variance_explanation: Annotated[str, field(default="", description="生产差异逐项解释说明（有差异时必填）")] = "",
    ) -> CostSettlementResult:
        """工单标准成本 0.00 守恒结算：自动核销并释放剩余预占、校验 0.00 平衡等式并过账总账。"""
        mo = tx.require(PpProductionOrder, order_id)
        if mo.status != "MO_INSPECTED":
            raise InvariantError("仅质检已判定状态的生产工单可以办理成本结算", code="SETTLE_STAGE_INVALID")
        pol = tx.require(PpPolicy, mo.policy_id)
        period = _validate_period(accounting_period)
        if period <= pol.closed_accounting_period:
            raise InvariantError(f"会计期间 {period} 已关账，严禁向已关闭期间过账结算凭证", code="ACCOUNTING_PERIOD_CLOSED")
        active_settlements = [
            s
            for s in tx.query(PpCostSettlement, order_id=mo.id)
            if s.voucher_type == "VOUCHER_SETTLEMENT" and s.status == "CST_POSTED"
        ]
        if active_settlements:
            raise InvariantError("该工单已存在生效成本结算凭证，严禁重复结算", code="DUPLICATE_COST_SETTLEMENT")

        # 核验所有检验批已完成全部合格/特采入库与全部报废隔离
        lots = tx.query(QmInspectionLot, order_id=mo.id)
        if not lots:
            raise InvariantError("缺少强制质量检验批记录，严禁办理工单成本结算", code="QUALITY_LOT_MISSING")
        for lot in lots:
            if lot.status not in ("LOT_RELEASED", "LOT_PARTIAL_RELEASED", "LOT_REJECTED"):
                raise InvariantError(f"检验批 {lot.id} 尚未完成终态判定，暂不可结算", code="QUALITY_LOT_UNFINISHED")
            expected_good = _q2(lot.release_qty + (lot.concession_qty if lot.concession_approved else _ZERO))
            if _q2(lot.received_into_stock_qty) != expected_good:
                raise InvariantError(
                    f"检验批 {lot.id} 尚有已放行/特采成品未完成入库（已入 {lot.received_into_stock_qty} / 应入 {expected_good}）",
                    code="UNRECEIVED_GOOD_STOCK_PENDING",
                )
            if _q2(lot.quarantined_scrap_qty) != _q2(lot.scrap_qty):
                raise InvariantError(
                    f"检验批 {lot.id} 尚有拒收报废品未完成物理隔离（已隔离 {lot.quarantined_scrap_qty} / 应隔离 {lot.scrap_qty}）",
                    code="UNQUARANTINED_SCRAP_PENDING",
                )

        # 自动核销所有有效预占并将未使用差额释放回可用库存（R_cons_04）
        released_total = _ZERO
        for rsv in tx.query(PpReservation, order_id=mo.id, status="RSV_ACTIVE"):
            unused = _q2(rsv.reserved_qty - rsv.consumed_qty - rsv.released_qty)
            if unused > _ZERO:
                comp = tx.require(PpMaterialSpec, rsv.material_id)
                comp.reserved_qty = _q2(comp.reserved_qty - unused)
                rsv.released_qty = _q2(rsv.released_qty + unused)
                released_total = _q2(released_total + unused)
            rsv.status = "RSV_CLEARED"

        # 归集实际投入与标准产出及废品损失，强校验 0.00 守恒等式
        fg_std = _q2(sum((r.standard_cost_amount for r in tx.query(PpGoodsReceipt, order_id=mo.id)), _ZERO))
        scrap_cost = _q2(sum((s.scrap_loss_amount for s in tx.query(PpScrapLoss, order_id=mo.id)), _ZERO))
        pv = _q2(price_variance)
        uv = _q2(usage_variance)
        ev = _q2(efficiency_variance)
        total_var = _q2(pv + uv + ev)
        lhs = _q2(mo.issued_material_cost + mo.reported_labor_cost + mo.reported_overhead_cost)
        rhs = _q2(fg_std + scrap_cost + total_var)
        imbalance = _q2(lhs - rhs)
        if imbalance != _ZERO:
            raise InvariantError(
                f"工单成本结算未满足 0.00 守恒等式（总投入 {lhs} ≠ 成品标准成本 {fg_std} + 废品损失 {scrap_cost} + 各项差异 {total_var}，残差 {imbalance}），严禁过账",
                code="COST_CONSERVATION_BROKEN",
            )
        if (pv != _ZERO or uv != _ZERO or ev != _ZERO) and not variance_explanation.strip():
            raise InvariantError("存在非零生产差异时必须逐项填写差异解释说明", code="VARIANCE_EXPLANATION_REQUIRED")

        cs = PpCostSettlement(
            order_id=mo.id,
            plant_code=str(tx.actor.rls_tags.get("plant_code") or DEFAULT_PLANT_CODE),
            voucher_type="VOUCHER_SETTLEMENT",
            accounting_period=period,
            direct_material_cost=mo.issued_material_cost,
            direct_labor_cost=mo.reported_labor_cost,
            manufacturing_overhead=mo.reported_overhead_cost,
            finished_standard_cost=fg_std,
            scrap_loss_cost=scrap_cost,
            price_variance=pv,
            usage_variance=uv,
            efficiency_variance=ev,
            variance_explanation=variance_explanation.strip(),
            imbalance_amount=_ZERO,
            posted_at=_as_utc(tx.now),
            status="CST_POSTED",
        )
        tx.add(cs)
        mo.wip_carried_amount = _ZERO
        mo.accounting_period = period
        mo.reopen_signed_shopfloor = False
        mo.reopen_signed_planner = False
        mo.reopen_signed_cost = False
        mo.status = "MO_SETTLED"
        mo.order_status_label = "已成本结算"

        tx.emit_service_call(
            GlPostingApi,
            "post_cost_settlement",
            params={
                "settlement_id": cs.id,
                "order_id": mo.id,
                "accounting_period": period,
                "material_cost": cs.direct_material_cost,
                "labor_cost": cs.direct_labor_cost,
                "overhead_cost": cs.manufacturing_overhead,
                "finished_std_cost": cs.finished_standard_cost,
                "scrap_loss": cs.scrap_loss_cost,
                "total_variance": total_var,
                "idem_key": f"gl-settle-{cs.id}",
            },
            idempotency_key=f"gl-settle-{cs.id}",
            dead_letter_role="ComplianceQualityRole",
        )
        return CostSettlementResult(
            settlement_id=cs.id,
            order_id=mo.id,
            total_input_cost=str(lhs),
            finished_standard_cost=str(fg_std),
            scrap_loss_cost=str(scrap_cost),
            total_variance=str(total_var),
            released_reservation_qty=str(released_total),
            status=mo.status,
        )

    @op(readonly=False, roles=("CostAccountantRole", "admin"))
    def close_production_order(
        self,
        tx: TxContext,
        *,
        order_id: Annotated[Ref.where(PpProductionOrder, status="MO_SETTLED"), field(description="已成本结算待归档的生产工单")],
    ) -> OrderStatusResult:
        """终态归档关闭已结算生产工单：关单后彻底不可逆，禁止任何领料、报工或冲销重开。"""
        mo = tx.require(PpProductionOrder, order_id)
        if mo.status != "MO_SETTLED":
            raise InvariantError("仅已完成标准成本结算的工单可以终态归档关单", code="CLOSE_STAGE_INVALID")
        mo.status = "MO_CLOSED"
        mo.order_status_label = "已归档关单"
        return OrderStatusResult(order_id=mo.id, status=mo.status)

    @op(readonly=False, roles=("ShopfloorSupervisorRole", "admin"))
    def request_order_reopen(
        self,
        tx: TxContext,
        *,
        order_id: Annotated[Ref.where(PpProductionOrder, status="MO_SETTLED"), field(description="已结算但未终态归档的生产工单")],
        reason: Annotated[str, field(description="申请三方会签重开及红字冲销事由")],
    ) -> OrderReopenRequestResult:
        """发起已结算工单三方会签重开申请：终态归档工单不可重开，须经三方会签并先红字冲销。"""
        mo = tx.require(PpProductionOrder, order_id)
        if mo.status == "MO_CLOSED":
            raise InvariantError("已归档关单的工单处于终态不可逆状态，召回或返工请新建独立返工工单", code="CLOSED_ORDER_IMMUTABLE")
        if mo.status != "MO_SETTLED":
            raise InvariantError("仅已结算状态的工单可发起三方会签重开申请", code="REOPEN_STAGE_INVALID")
        r = reason.strip()
        if not r:
            raise InvariantError("申请工单重开必须填写明确事由", code="REOPEN_REASON_REQUIRED")
        mo.status = "MO_REOPEN_PENDING"
        mo.order_status_label = "重开会签中"
        mo.reopen_reason = r
        mo.reopen_signed_shopfloor = True
        mo.reopen_signed_planner = False
        mo.reopen_signed_cost = False
        alert = QmComplianceAlertWorkItem(
            item_id=tx.generate_id(QmComplianceAlertWorkItem),
            alert_title=f"{mo.id}·工单重开三方会签",
            alert_status_label="待合规复核",
            order_id=mo.id,
            alert_type="ORDER_REOPEN_AUDIT",
            detail_note=f"生产工单 {mo.id} 发起已结算重开三方会签：{r}",
            from_role=tx.actor.role,
            reply_role="ComplianceQualityRole",
            to_target="ComplianceQualityRole",
            operation="review_compliance_alert",
            summary=f"【已结算工单重开审计】{mo.id} · 待三方会签与红字冲销",
            payload={"生产工单编号": mo.id, "重开事由": r},
        )
        tx.add(alert)
        return OrderReopenRequestResult(order_id=mo.id, status=mo.status, alert_work_item_id=alert.item_id)

    @op(readonly=False, roles=("ShopfloorSupervisorRole", "PlannerRole", "CostAccountantRole", "admin"))
    def countersign_order_reopen(
        self,
        tx: TxContext,
        *,
        order_id: Annotated[Ref.where(PpProductionOrder, status="MO_REOPEN_PENDING"), field(description="重开会签中的生产工单")],
    ) -> OrderReopenCountersignResult:
        """工单重开三方会签：分别由车间主管、生产计划员、成本会计实名确认会签。"""
        mo = tx.require(PpProductionOrder, order_id)
        if mo.status != "MO_REOPEN_PENDING":
            raise InvariantError("仅重开会签中状态的工单可签署会签", code="REOPEN_NOT_PENDING")
        role = tx.actor.role
        if role == "ShopfloorSupervisorRole":
            mo.reopen_signed_shopfloor = True
        elif role == "PlannerRole":
            mo.reopen_signed_planner = True
        elif role == "CostAccountantRole":
            mo.reopen_signed_cost = True
        else:
            mo.reopen_signed_shopfloor = True
            mo.reopen_signed_planner = True
            mo.reopen_signed_cost = True
        return OrderReopenCountersignResult(
            order_id=mo.id,
            shopfloor_signed=mo.reopen_signed_shopfloor,
            planner_signed=mo.reopen_signed_planner,
            cost_signed=mo.reopen_signed_cost,
        )

    @op(readonly=False, roles=("CostAccountantRole", "admin"))
    def execute_red_reversal_and_reopen(
        self,
        tx: TxContext,
        *,
        order_id: Annotated[Ref.where(PpProductionOrder, status="MO_REOPEN_PENDING"), field(description="三方会签齐备的重开工单")],
        reversal_period: Annotated[str, field(default="2026-12", description="红字冲销会计期间（YYYY-MM）")] = "2026-12",
    ) -> RedReversalResult:
        """过账红字冲销凭证并重开工单：强校验三方会签齐备与会计期间未关账，全额红字冲销原结算后恢复生产中。"""
        mo = tx.require(PpProductionOrder, order_id)
        if mo.status != "MO_REOPEN_PENDING":
            raise InvariantError("仅重开会签中状态的工单可执行红字冲销重开", code="REOPEN_NOT_PENDING")
        if not (mo.reopen_signed_shopfloor and mo.reopen_signed_planner and mo.reopen_signed_cost):
            raise InvariantError(
                "工单重开必须集齐车间主管、生产计划员、成本会计三方会签后方可红字冲销",
                code="REOPEN_COUNTERSIGN_INCOMPLETE",
            )
        pol = tx.require(PpPolicy, mo.policy_id)
        period = _validate_period(reversal_period)
        if period <= pol.closed_accounting_period:
            raise InvariantError(f"会计期间 {period} 已关账，严禁过账红字冲销凭证", code="ACCOUNTING_PERIOD_CLOSED")
        orig_list = [
            s
            for s in tx.query(PpCostSettlement, order_id=mo.id)
            if s.voucher_type == "VOUCHER_SETTLEMENT" and s.status == "CST_POSTED"
        ]
        if not orig_list:
            raise InvariantError("未找到可红字冲销的生效蓝字结算凭证", code="ORIG_SETTLEMENT_NOT_FOUND")
        orig = orig_list[-1]
        rev = PpCostSettlement(
            order_id=mo.id,
            plant_code=orig.plant_code,
            voucher_type="VOUCHER_RED_REVERSAL",
            accounting_period=period,
            direct_material_cost=_q2(-orig.direct_material_cost),
            direct_labor_cost=_q2(-orig.direct_labor_cost),
            manufacturing_overhead=_q2(-orig.manufacturing_overhead),
            finished_standard_cost=_q2(-orig.finished_standard_cost),
            scrap_loss_cost=_q2(-orig.scrap_loss_cost),
            price_variance=_q2(-orig.price_variance),
            usage_variance=_q2(-orig.usage_variance),
            efficiency_variance=_q2(-orig.efficiency_variance),
            variance_explanation=f"三方会签全额红字冲销原凭证 {orig.id}：{mo.reopen_reason}",
            imbalance_amount=_ZERO,
            posted_at=_as_utc(tx.now),
            status="CST_POSTED",
        )
        tx.add(rev)
        orig.status = "CST_REVERSED"
        orig.reversed_by_id = rev.id
        mo.status = "MO_IN_PRODUCTION"
        mo.order_status_label = "车间生产中"
        mo.accounting_period = period
        rev_amt = _q2(orig.direct_material_cost + orig.direct_labor_cost + orig.manufacturing_overhead)
        tx.emit_service_call(
            GlPostingApi,
            "post_red_reversal",
            params={
                "reversal_id": rev.id,
                "orig_settlement_id": orig.id,
                "order_id": mo.id,
                "accounting_period": period,
                "reversal_amount": rev_amt,
                "reason": mo.reopen_reason,
                "idem_key": f"gl-rev-{rev.id}",
            },
            idempotency_key=f"gl-rev-{rev.id}",
            dead_letter_role="ComplianceQualityRole",
        )
        return RedReversalResult(
            reversal_id=rev.id,
            orig_settlement_id=orig.id,
            reversal_amount=str(rev_amt),
            order_status=mo.order_status_label,
        )

    @op(readonly=False, roles=("ComplianceQualityRole", "admin"))
    def close_compliance_alert(
        self,
        tx: TxContext,
        *,
        item_id: Annotated[Ref[QmComplianceAlertWorkItem], field(description="质量与内控合规预警待办")],
        directive: Annotated[str, field(default="已核查处置并完成内控留痕归档", description="合规处置意见")] = "已核查处置并完成内控留痕归档",
    ) -> ComplianceAlertCloseResult:
        """办结质量与内控合规异常预警待办：记录合规处置意见并完成销项归档。"""
        wi = tx.require(QmComplianceAlertWorkItem, item_id)
        if wi.status not in ("OPEN", "IN_PROGRESS"):
            raise InvariantError("该合规预警待办已办结", code="ALERT_ALREADY_CLOSED")
        wi.status = "COMPLETED"
        wi.alert_status_label = "已核查闭环"
        wi.claimed_by = wi.claimed_by or tx.actor.actor_id
        wi.resolution = directive.strip() or "已合规处置归档"
        wi.result_payload = {"approved": True, "directive": wi.resolution}
        return ComplianceAlertCloseResult(item_id=wi.item_id, status=wi.status)

    @op(
        readonly=True,
        roles=(
            "MasterDataAdminRole",
            "PlannerRole",
            "ShopfloorSupervisorRole",
            "QualityCoordinatorRole",
            "WarehouseSupervisorRole",
            "CostAccountantRole",
            "ComplianceQualityRole",
            "admin",
        ),
    )
    def inspect_order_overview(
        self,
        ctx: ReadContext,
        *,
        order_id: Annotated[Ref[PpProductionOrder], field(description="生产工单")],
    ) -> dict[str, Any]:
        """生产工单全景看板：只读汇总进度、质检放行、预占核销与标准成本守恒状态。"""
        mo = ctx.get(PpProductionOrder, order_id)
        if mo is None:
            raise InvariantError(f"未找到生产工单 {order_id}", code="ORDER_NOT_FOUND")
        mat = ctx.get(PpMaterialSpec, mo.material_id)
        lots = ctx.query(QmInspectionLot, order_id=mo.id)
        reservations = ctx.query(PpReservation, order_id=mo.id)
        settlements = ctx.query(PpCostSettlement, order_id=mo.id)
        return {
            "生产工单号": mo.id,
            "产品批次号": mo.batch_no,
            "产成品编码": mat.material_code if mat else mo.material_id,
            "产成品名称": mat.material_name if mat else "",
            "工单状态": PpProductionOrder.__state_labels__.get(mo.status, mo.status),
            "会计期间": mo.accounting_period,
            "计划产量": str(mo.planned_qty),
            "完工报检量": str(mo.completed_qty),
            "合格及特采入库量": str(mo.received_good_qty),
            "报废隔离量": str(mo.scrapped_qty),
            "在制品结转额": str(mo.wip_carried_amount),
            "累计直接材料": str(mo.issued_material_cost),
            "累计直接人工": str(mo.reported_labor_cost),
            "累计制造费用": str(mo.reported_overhead_cost),
            "检验批汇总": [
                {
                    "检验批号": l.id,
                    "状态": QmInspectionLot.__state_labels__.get(l.status, l.status),
                    "放行量": str(l.release_qty),
                    "特采量": str(l.concession_qty),
                    "报废量": str(l.scrap_qty),
                    "抽样方案": f"AQL={l.locked_aql}/水平{l.locked_inspection_level}/n={l.locked_sample_size}/Ac={l.locked_ac}/Re={l.locked_re}",
                }
                for l in lots
            ],
            "预占台账数": len(reservations),
            "成本结算凭证数": len(settlements),
        }


# =====================================================================
# 9. 对外公开批次质量溯源查询台（public=True：精确批次白名单、零成本/BOM/PII 泄露）
# =====================================================================
@erp_pp_qm.service
class PublicBatchTracePortal(Service):
    """公开产品批次质量溯源查询台：面向客户与监管方按精确批次号只读查询脱敏质量放行摘要。"""

    public: ClassVar[bool] = True

    @op(readonly=True)
    def query_batch_trace(
        self,
        ctx: ReadContext,
        *,
        batch_no: Annotated[str, field(description="精确产品批次号（如 LOT-202612-001）")],
    ) -> dict[str, Any]:
        """按精确产品批次号查询质量溯源摘要：仅返回白名单脱敏摘要，物理屏蔽内部成本、BOM 配方与质检官个人隐私信息。"""
        bno = (batch_no or "").strip()
        if not bno:
            return {"已查到": False, "提示": "请输入精确的产品批次号"}
        lots = ctx.query(QmInspectionLot, batch_no=bno)
        if not lots:
            return {"已查到": False, "批次号": bno, "提示": "未查询到对应批次的质量检验放行记录"}
        lot = lots[-1]
        mat = ctx.get(PpMaterialSpec, lot.material_id)
        lab_orders = ctx.query(QmLabOrder, lot_id=lot.id)
        if not lot.requires_lab_report or lot.lab_report_status == "LOT_LAB_EXEMPT":
            lab_status = "免外部实验室复检"
        elif any(x.status == "LAB_SIGNED_PASSED" for x in lab_orders) or lot.lab_report_status == "LOT_LAB_PASSED":
            lab_status = "外部实验室已签署合格"
        elif any(x.status == "LAB_SIGNED_FAILED" for x in lab_orders) or lot.lab_report_status == "LOT_LAB_FAILED":
            lab_status = "外部实验室检测不合格"
        else:
            lab_status = "外部实验室检测待签署"

        return {
            "已查到": True,
            "批次号": lot.batch_no,
            "物料编码": mat.material_code if mat else "",
            "物料名称": mat.material_name if mat else "",
            "放行状态": QmInspectionLot.__state_labels__.get(lot.status, lot.status),
            "合格放行数量": str(lot.release_qty),
            "让步特采数量": str(lot.concession_qty),
            "受限使用说明": lot.concession_restriction or "无限制",
            "质检结论摘要": lot.conclusion or "检验进行中",
            "实验室检测状态": lab_status,
            "质检官资质校验码": lot.inspector_cert_hash or "待签发",
        }
