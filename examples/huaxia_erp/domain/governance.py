"""运营审批核销服务、五大业务岗位（Role）与显式 L2 价值流切片声明（governance）。

严守纯业务边界：所有岗位权限、操作指引与价值流均不含任何旧 ERP 同步技术耦合。
"""

from __future__ import annotations

from typing import Annotated

from openontology import InvariantError, Ref, Role, Service, TxContext, WorkItem, field, op, sop

from ._onto import APPROVER_ORGAN, ApprovalAppliedResult, huaxia_erp, m_fin, m_master, m_proc, m_sales, m_wh
from .collaboration import ApprovalTask, ReplenishmentTask
from .finance import FinanceService, FinanceVoucher
from .master_data import MasterDataService, Partner, Product, SettlementAccount, Warehouse
from .procurement import ProcurementService, PurchaseOrder, PurchaseStockDoc
from .sales import SalesOrder, SalesService, SalesStockDoc
from .warehouse import StockTransferDoc, WarehouseService


@m_master.service
class OperationsService(Service):
    """审批回执核销服务：根据外部审批主管办结或驳回的审批待办自动推进采购与销售订单状态。"""

    @op(readonly=False, roles=("OperationsManager", "ProcurementSpecialist", "SalesSpecialist", "admin"))
    def apply_approval_receipt(
        self,
        tx: TxContext,
        *,
        task_id: Annotated[Ref[ApprovalTask], field(description="审批待办")],
    ) -> ApprovalAppliedResult:
        """核销外部审批主管回执：依据已办结或已驳回审批待办自动推进采购订单或销售订单状态。"""
        task = tx.require(ApprovalTask, task_id)
        if task.status not in ("COMPLETED", "REJECTED"):
            raise InvariantError("该审批待办尚未处理完毕，无法核销回执", code="TASK_NOT_COMPLETED")

        receipt = task.result_payload or {}
        if task.status == "REJECTED":
            approved = False
            comment = str(task.resolution or "").strip() or "外部审批主管已驳回"
        else:
            approved = bool(receipt.get("approved"))
            comment = str(receipt.get("comment") or task.resolution or "").strip()
            if not comment:
                comment = "外部审批主管已同意" if approved else "外部审批主管未通过"

        if task.doc_category == "purchase_order":
            po = tx.require(PurchaseOrder, task.target_doc_id)
            if po.status != "pending_approval":
                return ApprovalAppliedResult(
                    doc_category="purchase_order",
                    doc_id=po.po_id,
                    status=po.status,
                    applied=False,
                )
            po.approval_comment = comment
            if approved:
                po.status = "approved"
            else:
                po.status = "rejected"
            return ApprovalAppliedResult(
                doc_category="purchase_order",
                doc_id=po.po_id,
                status=po.status,
                applied=True,
            )

        so = tx.require(SalesOrder, task.target_doc_id)
        if so.status != "pending_approval":
            return ApprovalAppliedResult(
                doc_category="sales_order",
                doc_id=so.so_id,
                status=so.status,
                applied=False,
            )
        so.approval_comment = comment
        if approved:
            so.status = "approved"
            so.special_price_approved = True
        else:
            so.status = "rejected"
            so.special_price_approved = False
        return ApprovalAppliedResult(
            doc_category="sales_order",
            doc_id=so.so_id,
            status=so.status,
            applied=True,
        )


@m_proc.role
class ProcurementSpecialist(Role):
    """采购专员：负责日常采购建单、响应以销定购补货、大额送审、驳回改单重提与供应商联络维护。"""

    allowed_actions = (
        ProcurementService.create_purchase_order,
        ProcurementService.revise_purchase_order,
        ProcurementService.create_purchase_from_sales_order,
        ProcurementService.create_purchase_stock_doc,
        PurchaseOrder.submit,
        PurchaseOrder.cancel,
        PurchaseStockDoc.cancel,
        Partner.update_contact,
        OperationsService.apply_approval_receipt,
        WorkItem.start,
        WorkItem.release,
        WorkItem.complete,
        WorkItem.reject,
    )
    can_delegate_to = (APPROVER_ORGAN,)

    @sop(trigger="日常补货采购、收到以销定购补货待办或采购单被驳回修改")
    def handle_procurement_workflow(self) -> str:
        """1. 采购建单前先查分仓库存与商品参考采购成本，确认供应商与入库仓库均处于启用状态；
        2. 收到销售专员发来的以销定购补货待办时，先认领待办，再使用「以销定购生成采购订单」直接按缺口生单并提交，生单完成后办结补货待办；
        3. 提交采购订单时：金额低于 5,000 元自动审核生效；达到或超过 5,000 元会自动送交外部审批主管审批；
        4. 若审批主管驳回，直接在原单使用「修改采购订单并重回草稿」调整数量或单价后重新提交，无需作废重录；
        5. 外部审批主管返回结论后，如单据仍处于待审批，可核销审批回执推动单据进入已审核或已驳回。"""


@m_sales.role
class SalesSpecialist(Role):
    """销售专员：负责客户销售开单、低于最低售价送特批、缺货发起以销定购协作与客户联络维护。"""

    allowed_actions = (
        SalesService.create_sales_order,
        SalesService.revise_sales_order,
        SalesService.create_sales_stock_doc,
        SalesOrder.submit,
        SalesOrder.request_replenishment,
        SalesOrder.cancel,
        SalesStockDoc.cancel,
        Partner.update_contact,
        OperationsService.apply_approval_receipt,
        WorkItem.start,
        WorkItem.release,
        WorkItem.complete,
    )
    can_delegate_to = ("ProcurementSpecialist", APPROVER_ORGAN)

    @sop(trigger="客户下单报价、申请破价特批或发现库存不足需以销定购")
    def handle_sales_workflow(self) -> str:
        """1. 开具销售订单前先查商品参考销售价、最低售价与默认出库仓可用库存；
        2. 正常售价订单提交后自动审核生效；若存在低于最低售价的明细，提交后会自动送交外部审批主管办理破价特批；
        3. 若破价特批被驳回，可直接在原单修改售价重回草稿后再提交，或作废单据；
        4. 销售订单审核通过后，如默认出库仓现货不足，点「发起以销定购补货协作」向采购专员派发补货待办，待采购到货入库后再安排出库。"""


@m_wh.role
class WarehouseKeeper(Role):
    """仓库管理员：负责采购入库与退货、销售出库与退货、仓间调拨单的制单、审核与安全反审核。"""

    allowed_actions = (
        MasterDataService.record_stock_count,
        ProcurementService.create_purchase_stock_doc,
        SalesService.create_sales_stock_doc,
        WarehouseService.create_stock_transfer,
        PurchaseStockDoc.audit,
        PurchaseStockDoc.unaudit,
        PurchaseStockDoc.cancel,
        SalesStockDoc.audit,
        SalesStockDoc.unaudit,
        SalesStockDoc.cancel,
        StockTransferDoc.audit,
        StockTransferDoc.unaudit,
        StockTransferDoc.cancel,
    )

    @sop(trigger="供应商到货入库、客户发货出库、退货处理、跨仓调拨或库存盘点作业")
    def handle_warehouse_workflow(self) -> str:
        """1. 采购到货时核对关联采购订单并创建采购入库单，审核后自动增加分仓库存、增加供应商应付欠款并推进采购订单入库进度；
        2. 客户发货时先核查目标仓库可用库存与价格红线，创建销售出库单并审核，严禁负库存或未经特批的破价出库；
        3. 办理采购退货、销售退货或仓间调拨时，审核会自动原子更新库存台账；
        4. 若已审核出入库单需修改，须先确认未被财务收付款单核销且反审核不会导致库存变负，方可反审核回草稿；若已核销，须通知财务会计先反审核对应收付款单。"""


@m_fin.role
class FinanceAccountant(Role):
    """财务会计：负责客户收款核销、供应商付款核销、账户内部转账、资金防透支及财务单据反审核。"""

    allowed_actions = (
        FinanceService.create_customer_receipt,
        FinanceService.create_supplier_payment,
        FinanceService.create_internal_transfer,
        FinanceVoucher.audit,
        FinanceVoucher.unaudit,
        FinanceVoucher.cancel,
        SettlementAccount.update_profile,
        SettlementAccount.disable,
        SettlementAccount.enable,
        SettlementAccount.archive,
    )

    @sop(trigger="收到客户回款、向供应商付款、资金账户内部调拨或对账反审核")
    def handle_finance_workflow(self) -> str:
        """1. 收付款前先查询往来单位对账单，确认累计应收应付欠款及未核销出入库单余额；
        2. 办理客户收款或供应商付款时可关联对应出入库单核销，核销金额严禁超过该单剩余未核销欠款；
        3. 供应商付款与账户内部转账审核前系统会自动校验转出账户余额充足，严禁透支；
        4. 若仓库需要反审核已被核销的出入库单，须先反审核对应的收款单或付款单释放核销金额，再由仓管执行出入库反审核。"""


@m_master.role
class OperationsManager(Role):
    """运营主管：负责基础档案维护、库存盘点校准、审批回执核销、订单反审核与强制结单及全链路异常处理。"""

    allowed_actions = (
        MasterDataService.register_product,
        MasterDataService.register_warehouse,
        MasterDataService.register_partner,
        MasterDataService.register_settlement_account,
        MasterDataService.record_stock_count,
        OperationsService.apply_approval_receipt,
        Product.update_profile,
        Product.update_pricing,
        Product.disable,
        Product.enable,
        Product.archive,
        Warehouse.update_profile,
        Warehouse.disable,
        Warehouse.enable,
        Warehouse.archive,
        Partner.update_profile,
        Partner.update_contact,
        Partner.disable,
        Partner.enable,
        Partner.archive,
        SettlementAccount.update_profile,
        SettlementAccount.disable,
        SettlementAccount.enable,
        SettlementAccount.archive,
        ProcurementService.create_purchase_order,
        ProcurementService.revise_purchase_order,
        ProcurementService.create_purchase_from_sales_order,
        ProcurementService.create_purchase_stock_doc,
        SalesService.create_sales_order,
        SalesService.revise_sales_order,
        SalesService.create_sales_stock_doc,
        WarehouseService.create_stock_transfer,
        FinanceService.create_customer_receipt,
        FinanceService.create_supplier_payment,
        FinanceService.create_internal_transfer,
        PurchaseOrder.submit,
        PurchaseOrder.unaudit,
        PurchaseOrder.force_close,
        PurchaseOrder.cancel,
        SalesOrder.submit,
        SalesOrder.request_replenishment,
        SalesOrder.unaudit,
        SalesOrder.force_close,
        SalesOrder.cancel,
        PurchaseStockDoc.audit,
        PurchaseStockDoc.unaudit,
        PurchaseStockDoc.cancel,
        SalesStockDoc.audit,
        SalesStockDoc.unaudit,
        SalesStockDoc.cancel,
        StockTransferDoc.audit,
        StockTransferDoc.unaudit,
        StockTransferDoc.cancel,
        FinanceVoucher.audit,
        FinanceVoucher.unaudit,
        FinanceVoucher.cancel,
        WorkItem.start,
        WorkItem.release,
        WorkItem.complete,
        WorkItem.reject,
    )
    can_delegate_to = (
        "ProcurementSpecialist",
        "SalesSpecialist",
        "WarehouseKeeper",
        "FinanceAccountant",
        APPROVER_ORGAN,
    )

    @sop(trigger="主数据维护、审批回执核销、订单反审核、强制结单或异常待办处置")
    def handle_operations_governance(self) -> str:
        """1. 负责维护商品、仓库、往来单位、结算账户基础档案与库存盘点校准；
        2. 外部审批主管办结大额采购审批或销售破价特批待办后，及时核销审批回执推动订单进入已审核或已驳回；
        3. 订单尚未发生出入库需改单时可执行反审核回草稿；若订单部分履约后确认不再继续收发货，核实后执行强制结单；
        4. 定期查看经营总览并处理异常告警待办，统筹协调采购、销售、仓储与财务闭环畅通。"""


# =====================================================================
# 显式 L2 核心价值流切片声明（清晰分层、每条 <= 15 节点、零跨流杂音）
# =====================================================================
huaxia_erp.flow(
    "purchase_flow",
    title="采购订单与入库主流程",
    description="采购下单、大额审批与采购入库退货端到端协同流",
    entities=(PurchaseOrder, PurchaseStockDoc),
    roles=(ProcurementSpecialist, WarehouseKeeper),
    work_items=(ApprovalTask,),
)
huaxia_erp.flow(
    "sales_flow",
    title="销售订单、特批与出库主流程",
    description="客户开单、破价特批、以销定购补货协作及销售出库退货端到端协同流",
    entities=(SalesOrder, SalesStockDoc),
    roles=(SalesSpecialist, WarehouseKeeper),
    work_items=(ApprovalTask, ReplenishmentTask),
)
huaxia_erp.flow(
    "transfer_flow",
    title="仓间调拨主流程",
    description="跨仓库商品调拨制单、审核与安全反审核闭环",
    entities=(StockTransferDoc,),
    roles=(WarehouseKeeper,),
)
huaxia_erp.flow(
    "finance_flow",
    title="财务收付款与账户转账主流程",
    description="客户收款核销、供应商付款核销、账户内部转账及安全反审核闭环",
    entities=(FinanceVoucher,),
    roles=(FinanceAccountant,),
)
