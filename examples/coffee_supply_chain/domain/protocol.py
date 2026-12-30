"""第一步：标准供应链交换契约包（Pure PIM L1 符号主义协议）。

定义跨企业供应链协作与公共清算银行的标准强类型 DTO 契约接口：
- ``SupplierTradeInterface``（Requires）：下游买方向上游卖方查公开目录、提交标准采购单（PO -> SO）、确认验收入库；
- ``BuyerLogisticsInterface``（Requires）：上游卖方向下游买方推送标准发货通知（ASN），建立跨世界在途实物追踪；
- ``BankClearingInterface``（Requires）：企业向公共清算银行申请锁定担保托管凭证（EscrowVoucher）、按验收凭证放款或撤单退回，确保全链四式货币守恒（0.00 偏差）。

零数据库、零网络、零运行态依赖；所有参与企业保持完全独立的主权世界与私有账本。
"""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Any

from openontology import ServiceInterface, field, readonly


class SupplierTradeContract(ServiceInterface):
    """标准上游供应商贸易接口（Requires）：公开目录查询、幂等下达采购单与验收入库确认。"""

    @readonly
    def query_public_catalog(
        self,
        sku_code: Annotated[str, field(default="", description="按标准商品编码筛选（留空查全部在售目录）")] = "",
    ) -> list[dict[str, Any]]:
        """查询供应商对外公开在售目录（仅含商品编码、名称、标准单价、可供状态与交期，不含成本与总库存机密）。"""
        ...

    def submit_purchase_order(
        self,
        idempotency_key: Annotated[str, field(description="跨世界幂等订单键")],
        buyer_org: Annotated[str, field(description="买方机构标识")],
        buyer_po_id: Annotated[str, field(description="买方采购订单号")],
        sku_code: Annotated[str, field(description="标准商品编码")],
        quantity_kg: Annotated[Decimal, field(description="采购数量（公斤）")],
        escrow_code: Annotated[str, field(description="公共清算银行担保托管凭证号")],
    ) -> dict[str, Any]:
        """向供应商幂等提交标准采购单：供应商校验商品、可供量与托管凭证后生成对应销售单，或明确拒单。"""
        ...

    def acknowledge_goods_receipt(
        self,
        idempotency_key: Annotated[str, field(description="跨世界幂等验收键")],
        buyer_org: Annotated[str, field(description="买方机构标识")],
        seller_so_id: Annotated[str, field(description="卖方销售订单号")],
        shipment_id: Annotated[str, field(description="卖方发货单号")],
        accepted_kg: Annotated[Decimal, field(description="实收合格数量（公斤）")],
        rejected_kg: Annotated[Decimal, field(default=Decimal("0.00"), description="拒收数量（公斤）")] = Decimal("0.00"),
    ) -> dict[str, Any]:
        """买方验收入库后向卖方回传标准签收确认，同步核销在途物资并触发银行放款结算。"""
        ...


class BuyerLogisticsContract(ServiceInterface):
    """标准下游买方物流通知接口（Requires）：卖方出库发货后向买方推送标准提前发货通知（ASN）。"""

    def notify_shipment_dispatched(
        self,
        idempotency_key: Annotated[str, field(description="跨世界幂等发货键")],
        seller_org: Annotated[str, field(description="卖方机构标识")],
        buyer_po_id: Annotated[str, field(description="买方采购订单号")],
        seller_so_id: Annotated[str, field(description="卖方销售订单号")],
        shipment_id: Annotated[str, field(description="卖方发货单号")],
        sku_code: Annotated[str, field(description="标准商品编码")],
        shipped_kg: Annotated[Decimal, field(description="实际发货数量（公斤）")],
    ) -> dict[str, Any]:
        """向买方推送标准发货通知，标记买方采购单进入在途待验收状态。"""
        ...


class BankClearingContract(ServiceInterface):
    """标准公共清算银行接口（Requires）：担保托管锁资、验收条件放款与拒单全额退回。"""

    def lock_escrow_voucher(
        self,
        idempotency_key: Annotated[str, field(description="跨世界幂等锁资键")],
        payer_account_id: Annotated[str, field(description="付款方银行账号")],
        payee_account_id: Annotated[str, field(description="收款方银行账号")],
        amount: Annotated[Decimal, field(description="锁定金额（元）")],
        reference_no: Annotated[str, field(description="关联业务单号")],
        escrow_code: Annotated[str, field(default="", description="可选指定托管凭证号（留空由银行自动生成）")] = "",
    ) -> dict[str, Any]:
        """在公共清算银行原子冻结付款方资金并签发限定金额与收款方的担保托管凭证。"""
        ...

    def release_escrow_voucher(
        self,
        idempotency_key: Annotated[str, field(description="跨世界幂等放款键")],
        escrow_code: Annotated[str, field(description="担保托管凭证号")],
        release_amount: Annotated[Decimal, field(description="实际放款金额（元，不得超过锁定余额）")],
        delivery_proof: Annotated[str, field(description="签收/交割凭证号")],
    ) -> dict[str, Any]:
        """凭买方验收入库凭证通知银行将托管资金原子划转至收款方，余款自动退回付款方。"""
        ...

    def refund_escrow_voucher(
        self,
        idempotency_key: Annotated[str, field(description="跨世界幂等退款键")],
        escrow_code: Annotated[str, field(description="担保托管凭证号")],
        reason: Annotated[str, field(description="撤单或拒单原因")],
    ) -> dict[str, Any]:
        """卖方明确拒单或交易取消时，全额解冻并原路退回付款方可用余额。"""
        ...


class EscrowVerifyContract(ServiceInterface):
    """公共清算银行托管凭证公开验真接口（制度锚点，零商业 Schema 依赖，仅核验真伪、收款方与额度）。"""

    @readonly
    def verify_escrow(
        self,
        escrow_code: Annotated[str, field(description="待核验的公共清算银行托管凭证号（如 ESC-001）")],
        expected_payee_account_id: Annotated[str, field(description="卖方预期收款银行账号")],
    ) -> dict[str, Any]:
        """只读核验托管凭证是否有效、收款方是否匹配及锁定金额（绝不泄露任何账户总余额）。"""
        ...

    def attest_order_escrow(
        self,
        idempotency_key: Annotated[str, field(description="幂等验真键")],
        order_ref: Annotated[str, field(description="卖方成交单号")],
        escrow_code: Annotated[str, field(description="托管凭证号")],
        expected_payee_account_id: Annotated[str, field(description="卖方收款银行账号")],
        required_amount: Annotated[Decimal, field(description="成交单应付总额（元）")],
    ) -> dict[str, Any]:
        """提交后复核托管凭证真伪与足额性：若为伪造、错收款方或金额不足则触发明确拒收自动作废成交单。"""
        ...


__all__ = [
    "SupplierTradeContract",
    "BuyerLogisticsContract",
    "BankClearingContract",
    "EscrowVerifyContract",
]
