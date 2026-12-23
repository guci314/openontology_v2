"""跨岗位审批与以销定购协作契约（纯业务外部协作者与协作待办）。

注意：仅声明真实业务协作者（外部审批主管收件箱）；遗留 ERP 镜像同步完全归 PSM runtime 透明托管。
"""

from __future__ import annotations

from typing import Any

from openontology import AgentInterface, Ref, WorkItem, field, skill

from ._onto import ApprovalCategoryLiteral, ApprovalReceipt, huaxia_erp
from .master_data import Warehouse


class ApprovalDirectorOrgan(AgentInterface):
    """外部审批主管收件箱：承接大额采购订单审批与销售破价特批，并返回结构化审批意见。"""

    @skill()
    def review_order_approval(self, summary: str, detail: dict[str, Any]) -> dict[str, Any]:
        """审核大额采购订单或销售破价特批申请并返回审批结论。"""
        ...


huaxia_erp.use(ApprovalDirectorOrgan, trust="organ")


@huaxia_erp.entity
class ApprovalTask(WorkItem):
    """审批待办：承接大额采购订单审批与销售破价特批，等待外部审批主管返回审批结论。"""

    __result_model__ = ApprovalReceipt
    item_id: str = field(primary_key=True, auto_generate=True, id_prefix="APR-", description="审批待办编号")
    doc_category: ApprovalCategoryLiteral = field(
        choices=("purchase_order", "sales_order"),
        choice_labels={"purchase_order": "采购订单", "sales_order": "销售订单"},
        description="审批单据类型",
    )
    target_doc_id: str = field(index=True, description="关联业务单号")


@huaxia_erp.entity
class ReplenishmentTask(WorkItem):
    """以销定购补货待办：销售订单存在现货缺口时，由销售专员向采购专员发起补货协同。"""

    item_id: str = field(primary_key=True, auto_generate=True, id_prefix="REP-", description="补货待办编号")
    so_id: Ref["SalesOrder"] = field(index=True, description="关联销售订单")
    warehouse_id: Ref[Warehouse] = field(index=True, description="缺货出库仓库")
