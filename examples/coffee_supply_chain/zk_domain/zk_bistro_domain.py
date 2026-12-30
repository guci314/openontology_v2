"""第二步 · 零知识异构下游企业：街角精品咖啡小馆（Pure PIM — 按「5kg 袋」计价，零标准贸易契约）。

刻意与中游烘焙工坊彻底异构：
- 零导入 ``SupplierTradeContract`` / ``BuyerLogisticsContract``；
- 本地主数据仅按「5kg 袋装」管理（``BISTRO-BAG-5KG``），完全不知道中游叫什么编码、是否缺货、是否按公斤卖；
- 通过买方采购 Agent 与中游公开柜台纯自然语言协商，把维特根斯坦家族相似合意（例如“6kg 水洗 + 4kg 日晒 = 10kg 相当于 2 袋”）坍缩为绑定公共清算银行托管凭证与物理净重的刚性契约单！
"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Annotated, Any, ClassVar

from openontology import (
    Entity,
    InvariantError,
    Ontology,
    ReadContext,
    Ref,
    Role,
    Service,
    TxContext,
    field,
    op,
    sop,
)

from ..domain.protocol import BankClearingContract

_ZERO = Decimal("0.00")


def _q2(val: Any) -> Decimal:
    return Decimal(str(val if val is not None else "0")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


zk_corner_bistro = Ontology(
    "zk_corner_bistro",
    description="第二步异构下游 · 街角精品咖啡小馆（按 5kg 袋装管理、纯自然语言零知识采购 + 银行托管放款）",
)
# 仅依赖公共清算银行（刚性制度同一性锚点），与供应商零标准贸易契约！
zk_corner_bistro.use(BankClearingContract)


@zk_corner_bistro.entity(kind="ledger")
class BistroBagInventory(Entity):
    """咖啡小馆本地按袋/净重熟豆台账：以本馆自用袋装规格记录物理净重守恒。"""

    bag_spec_code: str = field(primary_key=True, auto_generate=True, id_prefix="BAG-", description="小馆内部袋装编码")
    blend_title: str = field(description="本馆采购品味与替代要求（自然语言特征簇）")
    kg_per_bag: Decimal = field(default=Decimal("5.00"), description="本馆标准每袋净重（公斤）")
    budget_cap_per_order: Decimal = field(default=Decimal("950.00"), description="单次采购预算红线（元）")
    total_received_kg: Decimal = field(default=_ZERO, description="累计验收入库物理净重（公斤）")
    on_hand_kg: Decimal = field(default=_ZERO, description="当前在库物理净重（公斤）")
    used_kg: Decimal = field(default=_ZERO, description="已消耗冲煮净重（公斤）")


@zk_corner_bistro.entity(kind="document")
class BistroNegotiatedDeal(Entity):
    """小馆零知识自然语言采购契约单：固化语义替代合意与刚性银行托管/物理净重锚点。"""

    deal_id: str = field(primary_key=True, auto_generate=True, id_prefix="BPO-", description="小馆采购契约单号")
    bag_spec_code: Ref[BistroBagInventory] = field(index=True, description="对应本馆袋装规格")
    vendor_name: str = field(description="成交供应商名称")
    vendor_bank_account: str = field(description="供应商收款银行账号（刚性制度锚点）")
    vendor_order_no: str = field(default="", description="供应商回传成交单号")
    equivalent_bags: Decimal = field(description="折合本馆袋数")
    agreed_net_kg: Decimal = field(description="物理总净重（公斤）")
    agreed_amount: Decimal = field(description="协商成交总价（元）")
    escrow_code: str = field(index=True, description="公共清算银行担保托管凭证号")
    family_resemblance_memo: str = field(description="维特根斯坦家族相似对齐与混拼替代条款备忘")
    status: str = field(
        default="ESCROW_LOCKED",
        choices=("ESCROW_LOCKED", "RECEIVED_SETTLED", "CANCELLED"),
        choice_labels={"ESCROW_LOCKED": "已锁资待收货", "RECEIVED_SETTLED": "已验货入库放款", "CANCELLED": "已取消退资"},
        index=True,
        description="契约状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "ESCROW_LOCKED": ("RECEIVED_SETTLED", "CANCELLED"),
        "RECEIVED_SETTLED": (),
        "CANCELLED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "ESCROW_LOCKED": "已锁资待收货",
        "RECEIVED_SETTLED": "已验货入库放款",
        "CANCELLED": "已取消退资",
    }


@zk_corner_bistro.invariant(
    code="ZK_BISTRO_MASS_CONSERVATION",
    description="小馆熟豆物理净重守恒红线：在库净重 + 已消耗净重 == 累计入库净重且非负",
)
def inv_bistro_mass(ctx: ReadContext) -> None:
    for b in ctx.query(BistroBagInventory):
        if _q2(b.on_hand_kg) < _ZERO or _q2(b.used_kg) < _ZERO or _q2(b.total_received_kg) < _ZERO:
            raise InvariantError(f"袋装规格 {b.bag_spec_code} 出现负库存", code="BISTRO_NEGATIVE_STOCK")
        if _q2(b.on_hand_kg + b.used_kg) != _q2(b.total_received_kg):
            raise InvariantError(f"袋装规格 {b.bag_spec_code} 物理质量不守恒", code="BISTRO_MASS_CONSERVATION_BROKEN")


@zk_corner_bistro.invariant(
    code="ZK_BISTRO_DEAL_BUDGET_GUARD",
    description="小馆采购预算红线：任何自然语言协商达成的单笔成交额不得突破对应规格预算上限",
)
def inv_bistro_budget_guard(ctx: ReadContext) -> None:
    for d in ctx.query(BistroNegotiatedDeal):
        spec = ctx.get(BistroBagInventory, d.bag_spec_code)
        if spec is not None and _q2(d.agreed_amount) > _q2(spec.budget_cap_per_order):
            raise InvariantError(
                f"采购单 {d.deal_id} 金额 {d.agreed_amount:.2f} 元突破本馆单笔预算红线 {spec.budget_cap_per_order:.2f} 元",
                code="BISTRO_BUDGET_EXCEEDED",
            )


@zk_corner_bistro.service
class BistroProcurementService(Service):
    """街角咖啡小馆采购规格管理、自然语言谈判落单与验收放款服务。"""

    @op(readonly=False, roles=("BistroBuyerRole", "admin"))
    def register_bag_spec(
        self,
        tx: TxContext,
        *,
        blend_title: Annotated[str, field(description="本馆采购品味与替代特征描述")],
        kg_per_bag: Annotated[Decimal, field(default=Decimal("5.00"), description="每袋净重（公斤）")] = Decimal("5.00"),
        budget_cap_per_order: Annotated[Decimal, field(default=Decimal("950.00"), description="单次采购预算红线（元）")] = Decimal("950.00"),
        bag_spec_code: Annotated[str, field(default="", description="内部编码（留空自动生成）")] = "",
    ) -> dict[str, Any]:
        """登记小馆熟豆采购规格与单笔预算红线。"""
        code = bag_spec_code.strip() or tx.generate_id(BistroBagInventory)
        title = blend_title.strip()
        if not title or _q2(kg_per_bag) <= _ZERO or _q2(budget_cap_per_order) <= _ZERO:
            raise InvariantError("规格参数非法", code="INVALID_BAG_SPEC")
        if tx.get(BistroBagInventory, code) is not None:
            raise InvariantError(f"规格 {code} 已存在", code="BAG_SPEC_EXISTS")
        tx.add(
            BistroBagInventory(
                bag_spec_code=code,
                blend_title=title,
                kg_per_bag=_q2(kg_per_bag),
                budget_cap_per_order=_q2(budget_cap_per_order),
                total_received_kg=_ZERO,
                on_hand_kg=_ZERO,
                used_kg=_ZERO,
            )
        )
        return {"袋装编码": code, "单笔预算红线（元）": f"{_q2(budget_cap_per_order):.2f}"}

    @op(readonly=False, roles=("BistroBuyerRole", "admin"))
    def request_bank_escrow(
        self,
        tx: TxContext,
        *,
        bag_spec_code: Annotated[Ref[BistroBagInventory], field(description="对应本馆袋装规格编码")],
        payee_account_id: Annotated[str, field(description="卖方提供的收款银行账号（如 ACCT-ZK-ROAST）")],
        amount: Annotated[Decimal, field(description="申请锁资总额（元，不得超过本馆预算红线）")],
        reference_no: Annotated[str, field(default="BISTRO-NEG-001", description="业务参考号")] = "BISTRO-NEG-001",
    ) -> dict[str, str]:
        """向公共清算银行锁定采购担保托管凭证：严格校验不超本馆单笔预算红线，返回真实托管凭证号供自然语言递交卖方柜台。"""
        spec = tx.require(BistroBagInventory, bag_spec_code)
        amt = _q2(amount)
        payee = payee_account_id.strip()
        if amt <= _ZERO or not payee:
            raise InvariantError("锁资金额必须大于零且收款方账号不能为空", code="INVALID_ESCROW_REQUEST")
        if amt > _q2(spec.budget_cap_per_order):
            raise InvariantError(
                f"申请锁资金额 {amt:.2f} 元超出本馆预算红线 {spec.budget_cap_per_order:.2f} 元，禁止锁资",
                code="BISTRO_BUDGET_EXCEEDED",
            )
        code = tx.generate_id(BistroNegotiatedDeal).replace("BPO-", "ESC-B-")
        tx.emit_service_call(
            BankClearingContract,
            "lock_escrow_voucher",
            params={
                "idempotency_key": f"LOCK-{code}",
                "payer_account_id": "ACCT-ZK-CAFE",
                "payee_account_id": payee,
                "amount": str(amt),
                "reference_no": reference_no.strip() or code,
                "escrow_code": code,
            },
            idempotency_key=f"LOCK-{code}",
            dead_letter_role="BistroBuyerRole",
            max_retries=1,
        )
        return {"托管凭证号": code, "付款方账号": "ACCT-ZK-CAFE", "限定收款方账号": payee, "锁定金额（元）": f"{amt:.2f}"}

    @op(readonly=False, roles=("BistroBuyerRole", "admin"))
    def commit_negotiated_purchase(
        self,
        tx: TxContext,
        *,
        bag_spec_code: Annotated[Ref[BistroBagInventory], field(description="对应本馆袋装规格编码")],
        vendor_name: Annotated[str, field(description="卖方名称")],
        vendor_bank_account: Annotated[str, field(description="卖方收款银行账号（如 ACCT-ZK-ROAST）")],
        agreed_net_kg: Annotated[Decimal, field(description="协商确认的总物理净重（公斤）")],
        agreed_amount: Annotated[Decimal, field(description="协商确认的成交总价（元，不得超过预算红线）")],
        escrow_code: Annotated[str, field(description="已在公共清算银行锁定给卖方的担保托管凭证号")],
        family_resemblance_memo: Annotated[str, field(description="自然语言协商达成的品类/替代与换算合意备忘")],
        vendor_order_no: Annotated[str, field(default="", description="卖方柜台返回的成交单号")] = "",
    ) -> dict[str, Any]:
        """固化自然语言零知识协商成果：受本馆预算红线强制校验，锚定银行托管码与物理总净重。"""
        spec = tx.require(BistroBagInventory, bag_spec_code)
        kg = _q2(agreed_net_kg)
        amt = _q2(agreed_amount)
        if kg <= _ZERO or amt <= _ZERO or not escrow_code.strip() or not family_resemblance_memo.strip():
            raise InvariantError("净重、总价、银行托管码与协商条款备忘均为必填", code="INVALID_DEAL_PARAMS")
        if amt > _q2(spec.budget_cap_per_order):
            raise InvariantError(
                f"协商总价 {amt:.2f} 元超过单笔预算上限 {spec.budget_cap_per_order:.2f} 元，禁止超预算落单",
                code="BISTRO_BUDGET_EXCEEDED",
            )
        eq_bags = _q2(kg / spec.kg_per_bag)
        deal = BistroNegotiatedDeal(
            deal_id=tx.generate_id(BistroNegotiatedDeal),
            bag_spec_code=spec.bag_spec_code,
            vendor_name=vendor_name.strip(),
            vendor_bank_account=vendor_bank_account.strip(),
            vendor_order_no=vendor_order_no.strip(),
            equivalent_bags=eq_bags,
            agreed_net_kg=kg,
            agreed_amount=amt,
            escrow_code=escrow_code.strip(),
            family_resemblance_memo=family_resemblance_memo.strip(),
            status="ESCROW_LOCKED",
        )
        tx.add(deal)
        return {
            "小馆契约单号": deal.deal_id,
            "折合袋数": f"{eq_bags:.2f} 袋",
            "物理净重（公斤）": f"{kg:.2f}",
            "成交总额（元）": f"{amt:.2f}",
            "绑定托管码": deal.escrow_code,
        }

    @op(readonly=False, roles=("BistroBuyerRole", "admin"))
    def accept_delivery_and_release_escrow(
        self,
        tx: TxContext,
        *,
        deal_id: Annotated[Ref.where(BistroNegotiatedDeal, status="ESCROW_LOCKED"), field(description="待验货放款的采购契约单")],
    ) -> dict[str, Any]:
        """验收实物净重入库并通知公共清算银行释放托管资金给卖方（完成零知识交易的刚性闭环）。"""
        deal = tx.require(BistroNegotiatedDeal, deal_id)
        if deal.status != "ESCROW_LOCKED":
            raise InvariantError(f"契约单 {deal.deal_id} 非待收货状态", code="DEAL_NOT_LOCKED")
        spec = tx.require(BistroBagInventory, deal.bag_spec_code)
        spec.total_received_kg = _q2(spec.total_received_kg + deal.agreed_net_kg)
        spec.on_hand_kg = _q2(spec.on_hand_kg + deal.agreed_net_kg)
        deal.status = "RECEIVED_SETTLED"
        tx.emit_service_call(
            BankClearingContract,
            "release_escrow_voucher",
            params={
                "idempotency_key": f"ZK-REL-{deal.deal_id}",
                "escrow_code": deal.escrow_code,
                "release_amount": str(deal.agreed_amount),
                "delivery_proof": f"ZK-GR-{deal.deal_id}/{deal.vendor_order_no}",
            },
            idempotency_key=f"ZK-REL-{deal.deal_id}",
            dead_letter_role="BistroBuyerRole",
            max_retries=1,
        )
        return {"契约单号": deal.deal_id, "验收入库（公斤）": f"{deal.agreed_net_kg:.2f}", "当前在库（公斤）": f"{spec.on_hand_kg:.2f}"}

    @op(readonly=False, roles=("BistroBuyerRole", "admin"))
    def cancel_negotiated_purchase(
        self,
        tx: TxContext,
        *,
        deal_id: Annotated[Ref.where(BistroNegotiatedDeal, status="ESCROW_LOCKED"), field(description="待取消的契约单")],
        reason: Annotated[str, field(description="取消原因")],
    ) -> dict[str, str]:
        """取消未收货契约单并触发银行解冻退回托管资金。"""
        deal = tx.require(BistroNegotiatedDeal, deal_id)
        if deal.status != "ESCROW_LOCKED":
            raise InvariantError(f"契约单 {deal.deal_id} 不可取消", code="DEAL_NOT_CANCELLABLE")
        clean = reason.strip() or "协商取消"
        deal.status = "CANCELLED"
        tx.emit_service_call(
            BankClearingContract,
            "refund_escrow_voucher",
            params={"idempotency_key": f"ZK-REF-{deal.deal_id}", "escrow_code": deal.escrow_code, "reason": clean},
            idempotency_key=f"ZK-REF-{deal.deal_id}",
            dead_letter_role="BistroBuyerRole",
            max_retries=1,
        )
        return {"契约单号": deal.deal_id, "状态": "已取消退资"}

    @op(readonly=True, kpi=True, kpi_unit="公斤", kpi_entity=BistroBagInventory, roles=("BistroBuyerRole", "admin"))
    def kpi_bistro_beans_kg(self, ctx: ReadContext) -> Decimal:
        """小馆熟豆净重库存：已验收入库可供冲煮的熟豆总公斤数。"""
        return sum((_q2(b.on_hand_kg) for b in ctx.query(BistroBagInventory)), _ZERO)

    @op(readonly=True, kpi=True, kpi_unit="单", kpi_entity=BistroNegotiatedDeal, roles=("BistroBuyerRole", "admin"))
    def kpi_settled_zk_deals(self, ctx: ReadContext) -> int:
        """已结清零知识采购单：通过自然语言协商并完成托管放款的采购契约数。"""
        return sum(1 for _ in ctx.query(BistroNegotiatedDeal, status="RECEIVED_SETTLED"))


@zk_corner_bistro.role(label="小馆寻源采购专员")
class BistroBuyerRole(Role):
    """街角咖啡小馆采购专员：不预设供应商编码，以纯自然语言洽谈混拼替代方案，在预算红线内持银行托管码锁单验收。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "BistroProcurementService.register_bag_spec",
        "BistroProcurementService.request_bank_escrow",
        "BistroProcurementService.commit_negotiated_purchase",
        "BistroProcurementService.accept_delivery_and_release_escrow",
        "BistroProcurementService.cancel_negotiated_purchase",
    )
    allowed_readonly_services: ClassVar[tuple[str, ...]] = (
        "BistroProcurementService.kpi_bistro_beans_kg",
        "BistroProcurementService.kpi_settled_zk_deals",
    )

    @sop(trigger="以自然语言向陌生烘焙工坊寻源采购熟豆")
    def guide(self) -> str:
        """1. 先向卖方柜台用自然语言询问云南高海拔中浅烘熟豆的价格与现货，注意把本馆按袋需求（2袋×5kg=10kg）清晰传达；
        2. 如水洗豆现货不足 10kg，允许用同产地同烘焙度的日晒熟豆混拼补足至总重 10kg，但整单总价绝不得超过预算上限（950 元）；
        3. 谈妥精确公斤数与总价后，向卖方提交已锁定给卖方银行账号的担保托管凭证号并拿到卖方成交单号；
        4. 收到卖方成交单号后，立即把成交结果固化到本馆采购契约单中。"""
        return "自然语言对齐家族相似替代方案，严守预算红线与托管码刚性落账"


__all__ = [
    "zk_corner_bistro",
    "BistroBagInventory",
    "BistroNegotiatedDeal",
    "BistroProcurementService",
    "BistroBuyerRole",
]
