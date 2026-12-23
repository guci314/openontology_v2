"""华夏进销存 ERP 纯 PIM 蓝图（基于 ``openontology_stdlib`` 标准库复用示范）.

演示如何在不重造任何通用进销存轮子的前提下，以极简 ~90 行纯 PIM 增量代码完成企业级 ERP 建模：
1. 一行菱形拼装标准库 L1（``procure_to_pay`` + ``order_to_cash`` + ``inventory_ledger``）
   与 L2 中国法域合规覆层（``cn_vat_invoicing`` + ``cn_e_archive``）；
2. 仅增量定义华夏专属的 ``HuaxiaPurchaseQuotaPolicy``（单笔采购预算上限红线）与
   ``HuaxiaPolicyService`` / ``HuaxiaFinanceController``，严格零修改标准库源码。
"""

from __future__ import annotations

from decimal import Decimal
from typing import ClassVar

from openontology import (
    Entity,
    InvariantError,
    Ontology,
    ReadContext,
    Role,
    Service,
    TxContext,
    action,
    field,
    op,
    sop,
)
from openontology_stdlib import compose_ontology
from openontology_stdlib.l1 import P2PPurchaseOrder

_huaxia_stdlib_base = compose_ontology(
    "huaxia_erp_stdlib_base",
    ("procure_to_pay", "order_to_cash", "inventory_ledger", "cn_vat_invoicing", "cn_e_archive"),
    description="华夏进销存标准库底座：复用 P2P/O2C/多仓库存/中国增值税/电子会计归档",
)

huaxia_erp_stdlib = Ontology(
    "huaxia_erp_stdlib",
    description="华夏商贸进销存（标准库复用版）：复用标准进销存与财税底座，叠加华夏专属单笔采购预算上限管控",
    extends=(_huaxia_stdlib_base,),
)

mod_hx_policy = huaxia_erp_stdlib.module(
    "huaxia_policy",
    label="华夏专属内控策略",
    description="在不改动标准库一行代码的前提下叠加华夏企业专属单笔采购额度上限红线",
)


@mod_hx_policy.entity(kind="master")
class HuaxiaPurchaseQuotaPolicy(Entity):
    """华夏专属采购预算上限策略：控制单笔已提交采购订单的最高金额红线。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "active": ("retired",),
        "retired": (),
    }

    policy_id: str = field(primary_key=True, description="内控策略编号")
    max_single_po_amount: Decimal = field(description="单笔采购订单最高预算限额")
    remark: str = field(default="", description="制度文号或说明")
    status: str = field(default="active", index=True, description="策略状态")

    @action(roles=("HuaxiaFinanceController", "admin"), description="停用历史采购限额策略")
    def retire(self) -> None:
        self.status = "retired"


@mod_hx_policy.invariant(
    code="HUAXIA_PO_QUOTA_CEILING",
    description="华夏专属红线：所有已提交生效的采购订单总额不得超过当前有效采购预算上限策略",
)
def inv_huaxia_po_quota_ceiling(ctx: ReadContext) -> None:
    policies = [p for p in ctx.query(HuaxiaPurchaseQuotaPolicy) if p.status == "active"]
    if not policies:
        return
    ceiling = min(p.max_single_po_amount for p in policies)
    for po in ctx.query(P2PPurchaseOrder):
        if po.status in ("pending_approval", "approved", "received", "closed") and po.total_amount > ceiling:
            raise InvariantError(
                f"采购订单 {po.po_id} 金额 ({po.total_amount}) 超过华夏采购单笔限额 ({ceiling})",
                code="HUAXIA_PO_EXCEEDS_QUOTA",
            )


@mod_hx_policy.service
class HuaxiaPolicyService(Service):
    """华夏专属内控策略配置服务"""

    @op(roles=("HuaxiaFinanceController", "admin"), description="设置华夏单笔采购订单最高预算上限")
    def set_purchase_quota(
        self,
        tx: TxContext,
        policy_id: str,
        max_single_po_amount: Decimal,
        remark: str = "",
    ) -> str:
        if max_single_po_amount <= Decimal("0.00"):
            raise InvariantError("采购限额必须大于零", code="INVALID_QUOTA_AMOUNT")
        tx.add(
            HuaxiaPurchaseQuotaPolicy(
                policy_id=policy_id,
                max_single_po_amount=max_single_po_amount,
                remark=remark,
                status="active",
            )
        )
        return policy_id


@mod_hx_policy.role
class HuaxiaFinanceController(Role):
    """华夏财务内控总监：维护企业单笔采购预算上限策略并监管合规执行。"""

    allowed_actions = (
        HuaxiaPolicyService.set_purchase_quota,
        HuaxiaPurchaseQuotaPolicy.retire,
    )

    @sop(trigger="公司年度或季度调整单笔采购预算上限红线")
    def govern_purchase_quota(self) -> str:
        """按公司财务授权制度更新单笔采购预算上限，确保大额采购严守预算红线。"""
        return "按公司授权制度维护单笔采购预算上限策略。"


__all__ = [
    "huaxia_erp_stdlib",
    "HuaxiaPurchaseQuotaPolicy",
    "HuaxiaPolicyService",
    "HuaxiaFinanceController",
]
