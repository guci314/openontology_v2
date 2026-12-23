"""华夏进销存与财务一体化闭环 —— 共享本体实例、模块声明与值对象契约（纯 PIM）。

严守 RFC-0004 纯洁度与架构宪法第 6 条（PSM 透明原则）：
- 零数据库驱动、零网络通信、零运行态依赖；
- 零外部旧 ERP 同步字段、零同步状态、零外部单号回写动作；
- 全部 15 个核心业务对象划分为 5 个业务模块，显式标注 master / document / ledger 原语类别。
"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Literal

from openontology import Ontology, Value, field

huaxia_erp = Ontology(
    "huaxia_erp",
    description="企业核心进销存与财务一体化闭环协同",
)

# 五大业务模块（保持单一 ACID 事务、跨模块 Ref[T] 与全局红线）
m_master = huaxia_erp.module(
    "master_data",
    label="基础档案与台账",
    description="商品、仓库、往来单位、结算账户基础档案及分仓库存台账",
)
m_proc = huaxia_erp.module(
    "procurement",
    label="采购管理",
    description="采购订单、以销定购补货与采购出入库闭环",
)
m_sales = huaxia_erp.module(
    "sales",
    label="销售管理",
    description="销售订单、破价特批与销售出入库闭环",
)
m_wh = huaxia_erp.module(
    "warehouse",
    label="仓储调拨",
    description="跨仓库商品调拨与安全反审核",
)
m_fin = huaxia_erp.module(
    "finance",
    label="财务资金",
    description="客户收款核销、供应商付款核销、账户内部转账与经营查询",
)

PURCHASE_APPROVAL_THRESHOLD = Decimal("5000.00")
_TWO_DP = Decimal("0.01")
APPROVER_ORGAN = "ApprovalDirectorOrgan"

PartnerTypeLiteral = Literal["supplier", "customer", "both"]
PurchaseDocTypeLiteral = Literal["purchase_in", "purchase_return"]
SalesDocTypeLiteral = Literal["sales_out", "sales_return"]
VoucherTypeLiteral = Literal["customer_receipt", "supplier_payment", "internal_transfer"]
ApprovalCategoryLiteral = Literal["purchase_order", "sales_order"]


def _q2(val: Decimal | str | int | float) -> Decimal:
    return Decimal(str(val)).quantize(_TWO_DP, rounding=ROUND_HALF_UP)


def _clean_opt_ref(val: str | None) -> str | None:
    if val is None:
        return None
    clean = val.strip()
    return clean or None


def _stock_key(warehouse_id: str, product_id: str) -> str:
    return f"STK-{warehouse_id}-{product_id}"


# =====================================================================
# 共享复合值对象（纯业务回执与经营查询视图）
# =====================================================================
class ApprovalReceipt(Value):
    """外部审批主管结构化审批回执。"""

    approved: bool = field(description="是否审批通过")
    comment: str = field(description="审批意见")


class OrderCreatedResult(Value):
    """订单新建或修改回执。"""

    doc_id: str = field(description="单据编号")
    status: str = field(description="单据状态")
    total_qty: str = field(description="合计数量")
    total_amount: str = field(description="合计金额（元）")
    line_count: int = field(description="明细行数")
    note: str = field(default="", description="提示说明")


class StockDocCreatedResult(Value):
    """出入库单新建回执。"""

    doc_id: str = field(description="出入库单号")
    doc_type: str = field(description="单据类型")
    status: str = field(description="单据状态")
    total_qty: str = field(description="合计数量")
    total_amount: str = field(description="合计金额（元）")
    line_count: int = field(description="明细行数")


class TransferCreatedResult(Value):
    """仓间调拨单新建回执。"""

    transfer_id: str = field(description="调拨单号")
    status: str = field(description="单据状态")
    qty: str = field(description="调拨数量")


class VoucherCreatedResult(Value):
    """财务单据新建回执。"""

    voucher_id: str = field(description="财务单号")
    voucher_type: str = field(description="单据类型")
    status: str = field(description="单据状态")
    amount: str = field(description="发生金额（元）")


class ApprovalAppliedResult(Value):
    """审批回执核销结果。"""

    doc_category: str = field(description="单据类型")
    doc_id: str = field(description="业务单据号")
    status: str = field(description="更新后状态")
    applied: bool = field(description="是否生效")


class WarehouseStockLineView(Value):
    """商品分仓库存视图项。"""

    product_id: str = field(description="商品编号")
    barcode: str = field(description="商品条码")
    product_name: str = field(description="商品名称")
    unit: str = field(description="计量单位")
    warehouse_id: str = field(description="仓库编号")
    warehouse_name: str = field(description="仓库名称")
    available_qty: str = field(description="可用库存数量")
    ref_unit_cost: str = field(description="参考单位成本（元）")


class ProductStockQueryResult(Value):
    """商品分仓库存查询结果。"""

    total_qty: str = field(description="合计可用库存")
    record_count: int = field(description="分仓记录数")
    items: list[WarehouseStockLineView] = field(description="分仓库存明细")


class UnsettledDocView(Value):
    """往来待核销单据明细。"""

    doc_id: str = field(description="业务单据号")
    doc_type: str = field(description="单据类型")
    total_amount: str = field(description="单据金额（元）")
    settled_amount: str = field(description="已核销金额（元）")
    unsettled_amount: str = field(description="未核销欠款（元）")


class PartnerStatementResult(Value):
    """往来单位对账单结果。"""

    partner_id: str = field(description="往来单位编号")
    partner_name: str = field(description="往来单位名称")
    partner_type: str = field(description="单位类型")
    receivable_balance: str = field(description="累计应收欠款（元）")
    payable_balance: str = field(description="累计应付欠款（元）")
    unsettled_docs: list[UnsettledDocView] = field(description="待核销单据列表")


class BusinessOverviewResult(Value):
    """企业进销存财经营总览。"""

    product_count: int = field(description="商品档案数")
    warehouse_count: int = field(description="仓库档案数")
    partner_count: int = field(description="往来单位数")
    account_count: int = field(description="结算账户数")
    total_cash_balance: str = field(description="资金账户总余额（元）")
    total_receivable: str = field(description="累计应收欠款总额（元）")
    total_payable: str = field(description="累计应付欠款总额（元）")
    purchase_order_count: int = field(description="采购订单总数")
    sales_order_count: int = field(description="销售订单总数")
    pending_approval_count: int = field(description="待审批单据数")
