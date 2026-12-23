"""财务资金与经营查询模块（finance）。

纯业务建模：承载客户收款核销、供应商付款核销、账户内部转账、只读经营台账查询与跨单据全局红线，
零外部单号与同步技术字段。
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Annotated, ClassVar, Optional

from openontology import (
    Entity,
    InvariantError,
    ReadContext,
    Ref,
    Service,
    TxContext,
    action,
    field,
    op,
)

from ._onto import (
    BusinessOverviewResult,
    PartnerStatementResult,
    ProductStockQueryResult,
    UnsettledDocView,
    VoucherCreatedResult,
    VoucherTypeLiteral,
    WarehouseStockLineView,
    _clean_opt_ref,
    _q2,
    m_fin,
)
from .master_data import Partner, Product, SettlementAccount, Warehouse, WarehouseStock
from .procurement import PurchaseOrder, PurchaseOrderLine, PurchaseStockDoc, PurchaseStockLine
from .sales import SalesOrder, SalesOrderLine, SalesStockDoc, SalesStockLine
from .warehouse import StockTransferDoc


@m_fin.entity(kind="document")
class FinanceVoucher(Entity):
    """财务收付款与转账单：统一承载客户收款、供应商付款及账户内部转账，支持精确往来核销与反审核回滚。"""

    voucher_id: str = field(primary_key=True, auto_generate=True, id_prefix="FIN-{YYYY}-", description="财务单号")
    voucher_type: VoucherTypeLiteral = field(
        default="customer_receipt",
        choices=("customer_receipt", "supplier_payment", "internal_transfer"),
        choice_labels={
            "customer_receipt": "客户收款单",
            "supplier_payment": "供应商付款单",
            "internal_transfer": "账户内部转账单",
        },
        description="财务单据类型",
    )
    partner_id: Ref[Partner] | None = field(default=None, nullable=True, index=True, description="往来单位")
    account_id: Ref[SettlementAccount] = field(index=True, description="主结算账户")
    target_account_id: Ref[SettlementAccount] | None = field(
        default=None,
        nullable=True,
        index=True,
        description="转入结算账户",
    )
    amount: Decimal = field(description="发生金额（元）")
    related_sales_doc_id: Ref[SalesStockDoc] | None = field(
        default=None,
        nullable=True,
        index=True,
        description="关联核销销售出库单",
    )
    related_purchase_doc_id: Ref[PurchaseStockDoc] | None = field(
        default=None,
        nullable=True,
        index=True,
        description="关联核销采购入库单",
    )
    remark: str = field(default="", description="摘要与备注")
    created_at: datetime | None = field(default=None, nullable=True, description="制单时间")
    audited_at: datetime | None = field(default=None, nullable=True, description="审核时间")
    status: str = field(
        default="draft",
        choices=("draft", "audited", "cancelled"),
        choice_labels={"draft": "草稿", "audited": "已审核", "cancelled": "已作废"},
        description="单据状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "draft": ("audited", "cancelled"),
        "audited": ("draft",),
        "cancelled": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "draft": "草稿",
        "audited": "已审核",
        "cancelled": "已作废",
    }

    @action(roles=("FinanceAccountant", "OperationsManager", "admin"))
    def audit(self, tx: TxContext) -> None:
        """审核财务单据：联动更新结算账户余额、往来单位应收应付欠款及关联出入库单核销金额，严禁账户透支与超额核销。"""
        if self.status != "draft":
            raise InvariantError("仅草稿状态的财务单据允许审核", code="VOUCHER_NOT_DRAFT")
        amt = _q2(self.amount)
        if amt <= Decimal("0.00"):
            raise InvariantError("财务单据发生金额必须大于零", code="INVALID_VOUCHER_AMOUNT")
        account = tx.require(SettlementAccount, self.account_id)
        if account.status != "active":
            raise InvariantError(f"结算账户「{account.name}」已停用，禁止审核", code="ACCOUNT_UNAVAILABLE")

        if self.voucher_type == "customer_receipt":
            pid = _clean_opt_ref(self.partner_id)
            if not pid:
                raise InvariantError("客户收款单必须指定客户", code="PARTNER_REQUIRED")
            customer = tx.require(Partner, pid)
            if customer.status != "active" or customer.partner_type not in ("customer", "both"):
                raise InvariantError(f"客户「{customer.name}」当前不可收款", code="CUSTOMER_UNAVAILABLE")
            sdoc_id = _clean_opt_ref(self.related_sales_doc_id)
            if sdoc_id:
                sdoc = tx.require(SalesStockDoc, sdoc_id)
                if sdoc.status != "audited" or sdoc.sales_doc_type != "sales_out":
                    raise InvariantError("仅已审核的销售出库单支持收款核销", code="INVALID_SETTLEMENT_DOC")
                if sdoc.customer_id != customer.partner_id:
                    raise InvariantError("关联销售出库单客户与收款单客户不一致", code="SETTLEMENT_PARTNER_MISMATCH")
                unsettled = _q2(sdoc.total_amount - sdoc.settled_amount)
                if amt > unsettled:
                    raise InvariantError(
                        f"本次核销金额 {amt} 超过销售出库单剩余未核销欠款 {unsettled}",
                        code="OVER_SETTLEMENT",
                    )
                sdoc.settled_amount = _q2(sdoc.settled_amount + amt)
            account.current_balance = _q2(account.current_balance + amt)
            customer.receivable_balance = _q2(customer.receivable_balance - amt)
        elif self.voucher_type == "supplier_payment":
            pid = _clean_opt_ref(self.partner_id)
            if not pid:
                raise InvariantError("供应商付款单必须指定供应商", code="PARTNER_REQUIRED")
            supplier = tx.require(Partner, pid)
            if supplier.status != "active" or supplier.partner_type not in ("supplier", "both"):
                raise InvariantError(f"供应商「{supplier.name}」当前不可付款", code="SUPPLIER_UNAVAILABLE")
            if _q2(account.current_balance) < amt:
                raise InvariantError(
                    f"付款账户「{account.name}」余额不足：当前余额 {account.current_balance}，需付款 {amt}",
                    code="INSUFFICIENT_ACCOUNT_BALANCE",
                )
            pdoc_id = _clean_opt_ref(self.related_purchase_doc_id)
            if pdoc_id:
                pdoc = tx.require(PurchaseStockDoc, pdoc_id)
                if pdoc.status != "audited" or pdoc.purchase_doc_type != "purchase_in":
                    raise InvariantError("仅已审核的采购入库单支持付款核销", code="INVALID_SETTLEMENT_DOC")
                if pdoc.supplier_id != supplier.partner_id:
                    raise InvariantError("关联采购入库单供应商与付款单供应商不一致", code="SETTLEMENT_PARTNER_MISMATCH")
                unsettled = _q2(pdoc.total_amount - pdoc.settled_amount)
                if amt > unsettled:
                    raise InvariantError(
                        f"本次核销金额 {amt} 超过采购入库单剩余未核销欠款 {unsettled}",
                        code="OVER_SETTLEMENT",
                    )
                pdoc.settled_amount = _q2(pdoc.settled_amount + amt)
            account.current_balance = _q2(account.current_balance - amt)
            supplier.payable_balance = _q2(supplier.payable_balance - amt)
        else:
            target_id = _clean_opt_ref(self.target_account_id)
            if not target_id:
                raise InvariantError("账户内部转账单必须指定转入账户", code="TARGET_ACCOUNT_REQUIRED")
            if target_id == self.account_id:
                raise InvariantError("转出账户与转入账户不能相同", code="SAME_ACCOUNT_TRANSFER")
            target_account = tx.require(SettlementAccount, target_id)
            if target_account.status != "active":
                raise InvariantError(f"转入账户「{target_account.name}」已停用，禁止转账", code="ACCOUNT_UNAVAILABLE")
            if _q2(account.current_balance) < amt:
                raise InvariantError(
                    f"转出账户「{account.name}」余额不足：当前余额 {account.current_balance}，需转出 {amt}",
                    code="INSUFFICIENT_ACCOUNT_BALANCE",
                )
            account.current_balance = _q2(account.current_balance - amt)
            target_account.current_balance = _q2(target_account.current_balance + amt)

        self.status = "audited"
        self.audited_at = tx.now

    @action(roles=("FinanceAccountant", "OperationsManager", "admin"), requires_confirm=True)
    def unaudit(self, tx: TxContext) -> None:
        """反审核财务单据：精准回滚账户余额、往来欠款及业务单据已核销金额。"""
        if self.status != "audited":
            raise InvariantError("仅已审核的财务单据允许反审核", code="VOUCHER_NOT_AUDITED")
        amt = _q2(self.amount)
        account = tx.require(SettlementAccount, self.account_id)

        if self.voucher_type == "customer_receipt":
            if _q2(account.current_balance) < amt:
                raise InvariantError(
                    f"收款账户「{account.name}」当前余额 {account.current_balance} 不足，反审核收款单将导致账户透支",
                    code="UNAUDIT_NEGATIVE_BALANCE",
                )
            customer = tx.require(Partner, _clean_opt_ref(self.partner_id) or "")
            sdoc_id = _clean_opt_ref(self.related_sales_doc_id)
            if sdoc_id:
                sdoc = tx.require(SalesStockDoc, sdoc_id)
                sdoc.settled_amount = _q2(sdoc.settled_amount - amt)
            account.current_balance = _q2(account.current_balance - amt)
            customer.receivable_balance = _q2(customer.receivable_balance + amt)
        elif self.voucher_type == "supplier_payment":
            supplier = tx.require(Partner, _clean_opt_ref(self.partner_id) or "")
            pdoc_id = _clean_opt_ref(self.related_purchase_doc_id)
            if pdoc_id:
                pdoc = tx.require(PurchaseStockDoc, pdoc_id)
                pdoc.settled_amount = _q2(pdoc.settled_amount - amt)
            account.current_balance = _q2(account.current_balance + amt)
            supplier.payable_balance = _q2(supplier.payable_balance + amt)
        else:
            target_account = tx.require(SettlementAccount, _clean_opt_ref(self.target_account_id) or "")
            if _q2(target_account.current_balance) < amt:
                raise InvariantError(
                    f"转入账户「{target_account.name}」当前余额 {target_account.current_balance} 不足，反审核转账将导致账户透支",
                    code="UNAUDIT_NEGATIVE_BALANCE",
                )
            target_account.current_balance = _q2(target_account.current_balance - amt)
            account.current_balance = _q2(account.current_balance + amt)

        self.status = "draft"
        self.audited_at = None

    @action(roles=("FinanceAccountant", "OperationsManager", "admin"), requires_confirm=True)
    def cancel(
        self,
        tx: TxContext,
        *,
        reason: Annotated[str, field(description="作废原因")],
    ) -> None:
        """作废财务单据：仅草稿态财务单据允许作废。"""
        if self.status != "draft":
            raise InvariantError("仅草稿状态的财务单据允许作废，已审核单据请先反审核", code="VOUCHER_CANNOT_CANCEL")
        clean = reason.strip()
        if not clean:
            raise InvariantError("作废单据必须填写原因", code="CANCEL_REASON_REQUIRED")
        self.status = "cancelled"
        self.remark = f"{self.remark}；作废：{clean}".strip("；")


@m_fin.service
class FinanceService(Service):
    """财务资金与往来核销服务：处理客户收款单、供应商付款单与账户内部转账单制单。"""

    @op(readonly=False, roles=("FinanceAccountant", "OperationsManager", "admin"))
    def create_customer_receipt(
        self,
        tx: TxContext,
        *,
        customer_id: Annotated[Ref.where(Partner, status="active"), field(description="客户")],
        account_id: Annotated[Ref.where(SettlementAccount, status="active"), field(description="收款结算账户")],
        amount: Annotated[Decimal, field(description="收款金额（元）")],
        related_sales_doc_id: Annotated[
            Optional[Ref[SalesStockDoc]],
            field(default=None, description="关联核销销售出库单（可选）"),
        ] = None,
        remark: Annotated[str, field(default="", description="收款备注")] = "",
        voucher_id: Annotated[str, field(default="", description="收款单号（留空自动生成）")] = "",
    ) -> VoucherCreatedResult:
        """创建客户收款单草稿：支持可选关联已审核销售出库单进行往来核销。"""
        customer = tx.require(Partner, customer_id)
        if customer.status != "active" or customer.partner_type not in ("customer", "both"):
            raise InvariantError(f"客户「{customer.name}」当前不可收款", code="CUSTOMER_UNAVAILABLE")
        account = tx.require(SettlementAccount, account_id)
        if account.status != "active":
            raise InvariantError(f"结算账户「{account.name}」已停用", code="ACCOUNT_UNAVAILABLE")
        amt = _q2(amount)
        if amt <= Decimal("0.00"):
            raise InvariantError("收款金额必须大于零", code="INVALID_VOUCHER_AMOUNT")
        clean_ref = _clean_opt_ref(related_sales_doc_id)
        if clean_ref:
            sdoc = tx.require(SalesStockDoc, clean_ref)
            if sdoc.status != "audited" or sdoc.sales_doc_type != "sales_out":
                raise InvariantError("仅已审核的销售出库单支持关联收款核销", code="INVALID_SETTLEMENT_DOC")
            if sdoc.customer_id != customer_id:
                raise InvariantError("关联销售出库单客户与收款单客户不一致", code="SETTLEMENT_PARTNER_MISMATCH")

        resolved_id = voucher_id.strip() or tx.generate_id(FinanceVoucher)
        tx.add(
            FinanceVoucher(
                voucher_id=resolved_id,
                voucher_type="customer_receipt",
                partner_id=customer_id,
                account_id=account_id,
                target_account_id=None,
                amount=amt,
                related_sales_doc_id=clean_ref,
                related_purchase_doc_id=None,
                remark=remark.strip(),
                created_at=tx.now,
                status="draft",
            )
        )
        return VoucherCreatedResult(
            voucher_id=resolved_id,
            voucher_type="customer_receipt",
            status="draft",
            amount=str(amt),
        )

    @op(readonly=False, roles=("FinanceAccountant", "OperationsManager", "admin"))
    def create_supplier_payment(
        self,
        tx: TxContext,
        *,
        supplier_id: Annotated[Ref.where(Partner, status="active"), field(description="供应商")],
        account_id: Annotated[Ref.where(SettlementAccount, status="active"), field(description="付款结算账户")],
        amount: Annotated[Decimal, field(description="付款金额（元）")],
        related_purchase_doc_id: Annotated[
            Optional[Ref[PurchaseStockDoc]],
            field(default=None, description="关联核销采购入库单（可选）"),
        ] = None,
        remark: Annotated[str, field(default="", description="付款备注")] = "",
        voucher_id: Annotated[str, field(default="", description="付款单号（留空自动生成）")] = "",
    ) -> VoucherCreatedResult:
        """创建供应商付款单草稿：支持可选关联已审核采购入库单进行往来核销。"""
        supplier = tx.require(Partner, supplier_id)
        if supplier.status != "active" or supplier.partner_type not in ("supplier", "both"):
            raise InvariantError(f"供应商「{supplier.name}」当前不可付款", code="SUPPLIER_UNAVAILABLE")
        account = tx.require(SettlementAccount, account_id)
        if account.status != "active":
            raise InvariantError(f"结算账户「{account.name}」已停用", code="ACCOUNT_UNAVAILABLE")
        amt = _q2(amount)
        if amt <= Decimal("0.00"):
            raise InvariantError("付款金额必须大于零", code="INVALID_VOUCHER_AMOUNT")
        clean_ref = _clean_opt_ref(related_purchase_doc_id)
        if clean_ref:
            pdoc = tx.require(PurchaseStockDoc, clean_ref)
            if pdoc.status != "audited" or pdoc.purchase_doc_type != "purchase_in":
                raise InvariantError("仅已审核的采购入库单支持关联付款核销", code="INVALID_SETTLEMENT_DOC")
            if pdoc.supplier_id != supplier_id:
                raise InvariantError("关联采购入库单供应商与付款单供应商不一致", code="SETTLEMENT_PARTNER_MISMATCH")

        resolved_id = voucher_id.strip() or tx.generate_id(FinanceVoucher)
        tx.add(
            FinanceVoucher(
                voucher_id=resolved_id,
                voucher_type="supplier_payment",
                partner_id=supplier_id,
                account_id=account_id,
                target_account_id=None,
                amount=amt,
                related_sales_doc_id=None,
                related_purchase_doc_id=clean_ref,
                remark=remark.strip(),
                created_at=tx.now,
                status="draft",
            )
        )
        return VoucherCreatedResult(
            voucher_id=resolved_id,
            voucher_type="supplier_payment",
            status="draft",
            amount=str(amt),
        )

    @op(readonly=False, roles=("FinanceAccountant", "OperationsManager", "admin"))
    def create_internal_transfer(
        self,
        tx: TxContext,
        *,
        account_id: Annotated[Ref.where(SettlementAccount, status="active"), field(description="转出结算账户")],
        target_account_id: Annotated[Ref.where(SettlementAccount, status="active"), field(description="转入结算账户")],
        amount: Annotated[Decimal, field(description="转账金额（元）")],
        remark: Annotated[str, field(default="", description="转账备注")] = "",
        voucher_id: Annotated[str, field(default="", description="转账单号（留空自动生成）")] = "",
    ) -> VoucherCreatedResult:
        """创建账户内部转账单草稿：校验转出与转入账户不得相同且均已启用。"""
        if account_id == target_account_id:
            raise InvariantError("转出账户与转入账户不能相同", code="SAME_ACCOUNT_TRANSFER")
        from_acc = tx.require(SettlementAccount, account_id)
        to_acc = tx.require(SettlementAccount, target_account_id)
        if from_acc.status != "active" or to_acc.status != "active":
            raise InvariantError("转出账户或转入账户已停用", code="ACCOUNT_UNAVAILABLE")
        amt = _q2(amount)
        if amt <= Decimal("0.00"):
            raise InvariantError("转账金额必须大于零", code="INVALID_VOUCHER_AMOUNT")

        resolved_id = voucher_id.strip() or tx.generate_id(FinanceVoucher)
        tx.add(
            FinanceVoucher(
                voucher_id=resolved_id,
                voucher_type="internal_transfer",
                partner_id=None,
                account_id=account_id,
                target_account_id=target_account_id,
                amount=amt,
                related_sales_doc_id=None,
                related_purchase_doc_id=None,
                remark=remark.strip(),
                created_at=tx.now,
                status="draft",
            )
        )
        return VoucherCreatedResult(
            voucher_id=resolved_id,
            voucher_type="internal_transfer",
            status="draft",
            amount=str(amt),
        )


@m_fin.service
class ErpQueryService(Service):
    """经营台账与只读查询服务：提供商品分仓库存查询、往来单位对账单及经营总览汇总。"""

    @op(
        readonly=True,
        roles=(
            "ProcurementSpecialist",
            "SalesSpecialist",
            "WarehouseKeeper",
            "FinanceAccountant",
            "OperationsManager",
            "admin",
        ),
    )
    def query_product_stock(
        self,
        ctx: ReadContext,
        *,
        product_id: Annotated[Optional[Ref[Product]], field(default=None, description="商品（留空查全部）")] = None,
        warehouse_id: Annotated[Optional[Ref[Warehouse]], field(default=None, description="仓库（留空查全部）")] = None,
    ) -> ProductStockQueryResult:
        """查询商品分仓库存：按商品或仓库维度查看实时可用库存数量与参考成本。"""
        stocks = ctx.query(WarehouseStock)
        items: list[WarehouseStockLineView] = []
        total_qty = Decimal("0.00")
        pid_filter = _clean_opt_ref(product_id) or ""
        wh_filter = _clean_opt_ref(warehouse_id) or ""
        for st in stocks:
            if pid_filter and st.product_id != pid_filter:
                continue
            if wh_filter and st.warehouse_id != wh_filter:
                continue
            product = ctx.get(Product, st.product_id)
            warehouse = ctx.get(Warehouse, st.warehouse_id)
            qty = _q2(st.available_qty)
            total_qty = _q2(total_qty + qty)
            items.append(
                WarehouseStockLineView(
                    product_id=st.product_id,
                    barcode=product.barcode if product is not None else "",
                    product_name=product.name if product is not None else st.product_id,
                    unit=product.unit if product is not None else "件",
                    warehouse_id=st.warehouse_id,
                    warehouse_name=warehouse.name if warehouse is not None else st.warehouse_id,
                    available_qty=str(qty),
                    ref_unit_cost=str(_q2(st.ref_unit_cost)),
                )
            )
        return ProductStockQueryResult(
            total_qty=str(total_qty),
            record_count=len(items),
            items=items,
        )

    @op(
        readonly=True,
        roles=(
            "ProcurementSpecialist",
            "SalesSpecialist",
            "FinanceAccountant",
            "OperationsManager",
            "admin",
        ),
    )
    def query_partner_statement(
        self,
        ctx: ReadContext,
        *,
        partner_id: Annotated[Optional[Ref[Partner]], field(default=None, description="往来单位（必选）")] = None,
    ) -> PartnerStatementResult:
        """查询往来单位对账单：展示累计应收应付欠款及全部尚未核销完毕的出入库单明细。"""
        clean_pid = _clean_opt_ref(partner_id)
        if not clean_pid:
            raise InvariantError("请选择需要查询对账单的往来单位", code="PARTNER_REQUIRED")
        partner = ctx.require(Partner, clean_pid)
        unsettled: list[UnsettledDocView] = []
        for sdoc in ctx.query(SalesStockDoc, customer_id=clean_pid):
            if sdoc.status == "audited" and sdoc.sales_doc_type == "sales_out":
                rem = _q2(sdoc.total_amount - sdoc.settled_amount)
                if rem > Decimal("0.00"):
                    unsettled.append(
                        UnsettledDocView(
                            doc_id=sdoc.sales_doc_id,
                            doc_type="销售出库",
                            total_amount=str(_q2(sdoc.total_amount)),
                            settled_amount=str(_q2(sdoc.settled_amount)),
                            unsettled_amount=str(rem),
                        )
                    )
        for pdoc in ctx.query(PurchaseStockDoc, supplier_id=clean_pid):
            if pdoc.status == "audited" and pdoc.purchase_doc_type == "purchase_in":
                rem = _q2(pdoc.total_amount - pdoc.settled_amount)
                if rem > Decimal("0.00"):
                    unsettled.append(
                        UnsettledDocView(
                            doc_id=pdoc.purchase_doc_id,
                            doc_type="采购入库",
                            total_amount=str(_q2(pdoc.total_amount)),
                            settled_amount=str(_q2(pdoc.settled_amount)),
                            unsettled_amount=str(rem),
                        )
                    )
        return PartnerStatementResult(
            partner_id=partner.partner_id,
            partner_name=partner.name,
            partner_type=partner.partner_type,
            receivable_balance=str(_q2(partner.receivable_balance)),
            payable_balance=str(_q2(partner.payable_balance)),
            unsettled_docs=unsettled,
        )

    @op(
        readonly=True,
        roles=(
            "ProcurementSpecialist",
            "SalesSpecialist",
            "WarehouseKeeper",
            "FinanceAccountant",
            "OperationsManager",
            "admin",
        ),
    )
    def get_business_overview(self, ctx: ReadContext) -> BusinessOverviewResult:
        """查询企业经营总览：汇总基础档案数、资金账户总余额、应收应付欠款及待审批单据数。"""
        products = ctx.query(Product)
        warehouses = ctx.query(Warehouse)
        partners = ctx.query(Partner)
        accounts = ctx.query(SettlementAccount)
        pos = ctx.query(PurchaseOrder)
        sos = ctx.query(SalesOrder)
        total_cash = sum((_q2(a.current_balance) for a in accounts), Decimal("0.00"))
        total_rec = sum((_q2(p.receivable_balance) for p in partners), Decimal("0.00"))
        total_pay = sum((_q2(p.payable_balance) for p in partners), Decimal("0.00"))
        pending = sum(1 for po in pos if po.status == "pending_approval") + sum(
            1 for so in sos if so.status == "pending_approval"
        )
        return BusinessOverviewResult(
            product_count=len(products),
            warehouse_count=len(warehouses),
            partner_count=len(partners),
            account_count=len(accounts),
            total_cash_balance=str(_q2(total_cash)),
            total_receivable=str(_q2(total_rec)),
            total_payable=str(_q2(total_pay)),
            purchase_order_count=len(pos),
            sales_order_count=len(sos),
            pending_approval_count=pending,
        )


@m_fin.invariant(code="DOC_AMOUNT_MISMATCH")
def check_order_and_stock_totals_match_lines(tx: ReadContext) -> None:
    """采购订单、销售订单及出入库单的主表数量与金额必须与全部明细行严格一致。"""
    po_totals: dict[str, tuple[Decimal, Decimal]] = {}
    for ln in tx.query(PurchaseOrderLine):
        expected = _q2(ln.qty * ln.unit_price)
        if _q2(ln.line_amount) != expected:
            raise InvariantError(f"采购订单明细 {ln.line_id} 金额与数量乘单价不一致", code="DOC_AMOUNT_MISMATCH")
        q, a = po_totals.get(ln.po_id, (Decimal("0.00"), Decimal("0.00")))
        po_totals[ln.po_id] = (_q2(q + ln.qty), _q2(a + ln.line_amount))
    for po in tx.query(PurchaseOrder):
        if po.po_id in po_totals:
            q, a = po_totals[po.po_id]
            if _q2(po.total_qty) != q or _q2(po.total_amount) != a:
                raise InvariantError(f"采购订单 {po.po_id} 主表合计与明细行汇总不一致", code="DOC_AMOUNT_MISMATCH")

    so_totals: dict[str, tuple[Decimal, Decimal]] = {}
    for ln in tx.query(SalesOrderLine):
        expected = _q2(ln.qty * ln.unit_price)
        if _q2(ln.line_amount) != expected:
            raise InvariantError(f"销售订单明细 {ln.line_id} 金额与数量乘单价不一致", code="DOC_AMOUNT_MISMATCH")
        q, a = so_totals.get(ln.so_id, (Decimal("0.00"), Decimal("0.00")))
        so_totals[ln.so_id] = (_q2(q + ln.qty), _q2(a + ln.line_amount))
    for so in tx.query(SalesOrder):
        if so.so_id in so_totals:
            q, a = so_totals[so.so_id]
            if _q2(so.total_qty) != q or _q2(so.total_amount) != a:
                raise InvariantError(f"销售订单 {so.so_id} 主表合计与明细行汇总不一致", code="DOC_AMOUNT_MISMATCH")

    pstock_totals: dict[str, tuple[Decimal, Decimal]] = {}
    for ln in tx.query(PurchaseStockLine):
        expected = _q2(ln.qty * ln.unit_price)
        if _q2(ln.line_amount) != expected:
            raise InvariantError(f"采购出入库明细 {ln.line_id} 金额与数量乘单价不一致", code="DOC_AMOUNT_MISMATCH")
        q, a = pstock_totals.get(ln.purchase_doc_id, (Decimal("0.00"), Decimal("0.00")))
        pstock_totals[ln.purchase_doc_id] = (_q2(q + ln.qty), _q2(a + ln.line_amount))
    for doc in tx.query(PurchaseStockDoc):
        if doc.purchase_doc_id in pstock_totals:
            q, a = pstock_totals[doc.purchase_doc_id]
            if _q2(doc.total_qty) != q or _q2(doc.total_amount) != a:
                raise InvariantError(f"采购出入库单 {doc.purchase_doc_id} 主表合计与明细行汇总不一致", code="DOC_AMOUNT_MISMATCH")

    sstock_totals: dict[str, tuple[Decimal, Decimal]] = {}
    for ln in tx.query(SalesStockLine):
        expected = _q2(ln.qty * ln.unit_price)
        if _q2(ln.line_amount) != expected:
            raise InvariantError(f"销售出入库明细 {ln.line_id} 金额与数量乘单价不一致", code="DOC_AMOUNT_MISMATCH")
        q, a = sstock_totals.get(ln.sales_doc_id, (Decimal("0.00"), Decimal("0.00")))
        sstock_totals[ln.sales_doc_id] = (_q2(q + ln.qty), _q2(a + ln.line_amount))
    for doc in tx.query(SalesStockDoc):
        if doc.sales_doc_id in sstock_totals:
            q, a = sstock_totals[doc.sales_doc_id]
            if _q2(doc.total_qty) != q or _q2(doc.total_amount) != a:
                raise InvariantError(f"销售出入库单 {doc.sales_doc_id} 主表合计与明细行汇总不一致", code="DOC_AMOUNT_MISMATCH")


@m_fin.invariant(code="OVER_SETTLEMENT_INVARIANT")
def check_settlement_within_doc_amount(tx: ReadContext) -> None:
    """出入库单已核销金额必须在零至单据总额之间，且未审核单据已核销金额必须为零。"""
    for doc in tx.query(PurchaseStockDoc):
        settled = _q2(doc.settled_amount)
        if settled < Decimal("0.00") or settled > _q2(doc.total_amount):
            raise InvariantError(f"采购出入库单 {doc.purchase_doc_id} 已核销金额异常（{settled}）", code="OVER_SETTLEMENT_INVARIANT")
        if doc.status != "audited" and settled > Decimal("0.00"):
            raise InvariantError(f"未审核采购出入库单 {doc.purchase_doc_id} 不允许存在已核销金额", code="OVER_SETTLEMENT_INVARIANT")
    for doc in tx.query(SalesStockDoc):
        settled = _q2(doc.settled_amount)
        if settled < Decimal("0.00") or settled > _q2(doc.total_amount):
            raise InvariantError(f"销售出入库单 {doc.sales_doc_id} 已核销金额异常（{settled}）", code="OVER_SETTLEMENT_INVARIANT")
        if doc.status != "audited" and settled > Decimal("0.00"):
            raise InvariantError(f"未审核销售出入库单 {doc.sales_doc_id} 不允许存在已核销金额", code="OVER_SETTLEMENT_INVARIANT")


@m_fin.invariant(code="SELF_TRANSFER_FORBIDDEN")
def check_transfer_and_internal_distinct(tx: ReadContext) -> None:
    """仓间调拨单的调出与调入仓库不得相同；账户内部转账单的转出与转入账户不得相同。"""
    for trf in tx.query(StockTransferDoc):
        if trf.from_warehouse_id == trf.to_warehouse_id:
            raise InvariantError(f"调拨单 {trf.transfer_id} 调出仓库与调入仓库相同", code="SELF_TRANSFER_FORBIDDEN")
    for v in tx.query(FinanceVoucher):
        if v.voucher_type == "internal_transfer" and v.target_account_id == v.account_id:
            raise InvariantError(f"内部转账单 {v.voucher_id} 转出账户与转入账户相同", code="SELF_TRANSFER_FORBIDDEN")
