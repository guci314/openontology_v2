"""OpenOntology Standard Library — L1 Production & Value Transformation Pack (``production_bom``).

Extends ``inventory_ledger`` monotonically (diamond-safe). Provides real economic
value transformation so virtual societies can generate primary resources and transform
raw materials + labor into finished goods instead of zero-sum inventory shuffling:
* ``ProductionRecipe``    -- Governed BOM or primary extraction recipe (always requires >0 labor)
* ``ProductionWorkOrder`` -- Reserves input materials on release; atomically consumes inputs
  + logs verified labor hours + mints finished output into ``SiteStockBalance`` on completion
"""

from __future__ import annotations

from decimal import Decimal
from typing import ClassVar

from openontology import (
    Entity,
    InvariantError,
    Ontology,
    ReadContext,
    Ref,
    Role,
    Service,
    TxContext,
    action,
    field,
    op,
    sop,
)
from .inventory_ledger import SiteStockBalance, _get_or_init_stock, inventory_ledger
from .party_catalog import CatalogItem, StorageSite

_RECIPE_KINDS = ("extraction", "manufacturing")

production_bom = Ontology(
    "std_production_bom",
    description="标准生产与价值转化（BOM）：初级资源产出、配方工单领料预占与投入产出守恒完工入库",
    extends=(inventory_ledger,),
)

mod_prod = production_bom.module(
    "production",
    label="生产制造与价值转化",
    description="标准物料配方 BOM、生产工单下达领料、工时投入与成品完工入库闭环",
)


@mod_prod.entity(kind="master")
class ProductionRecipe(Entity):
    """标准生产配方（BOM）：定义初级资源采集或制造加工的投入产出比例与法定工时消耗。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "active": ("disabled", "archived"),
        "disabled": ("active", "archived"),
        "archived": (),
    }

    recipe_id: str = field(primary_key=True, description="配方编号")
    name: str = field(description="配方名称")
    recipe_kind: str = field(default="manufacturing", index=True, description="生产类型")
    input_sku: str = field(default="", index=True, description="投入原料编码（初级采集可为空）")
    input_qty_per_batch: Decimal = field(default=Decimal("0"), description="每批次消耗原料数量")
    output_sku: Ref[CatalogItem] = field(index=True, description="产出商品编码")
    output_qty_per_batch: Decimal = field(description="每批次产出成品数量")
    labor_hours_per_batch: Decimal = field(description="每批次所需标准工时")
    status: str = field(default="active", index=True, description="配方状态")

    @action(roles=("ProductionPlanner", "admin"), description="停用生产配方")
    def disable(self) -> None:
        self.status = "disabled"

    @action(roles=("ProductionPlanner", "admin"), description="恢复启用生产配方")
    def enable(self) -> None:
        self.status = "active"

    @action(roles=("ProductionPlanner", "admin"), description="归档生产配方")
    def archive(self) -> None:
        self.status = "archived"


@mod_prod.entity(kind="document")
class ProductionWorkOrder(Entity):
    """标准生产工单：下达时锁定原料库存，完工时原子扣减原料、核验工时并产出成品入库。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "draft": ("released", "cancelled"),
        "released": ("completed", "cancelled"),
        "completed": (),
        "cancelled": (),
    }

    wo_id: str = field(primary_key=True, description="生产工单号")
    recipe_id: Ref[ProductionRecipe] = field(index=True, description="采用配方")
    site_id: Ref[StorageSite] = field(index=True, description="生产作业仓库")
    batches: Decimal = field(description="计划生产批次数")
    recipe_kind: str = field(default="manufacturing", description="工单类型")
    planned_input_sku: str = field(default="", description="计划领用原料")
    planned_input_qty: Decimal = field(default=Decimal("0"), description="计划领用数量")
    planned_output_sku: Ref[CatalogItem] = field(index=True, description="计划产出商品")
    planned_output_qty: Decimal = field(description="计划产出数量")
    required_labor_hours: Decimal = field(description="标准需求工时")
    logged_labor_hours: Decimal = field(default=Decimal("0"), description="实际验收工时")
    remark: str = field(default="", description="工单备注")
    status: str = field(default="draft", index=True, description="工单状态")

    @action(roles=("ProductionPlanner", "admin"), description="下达生产工单并锁定原料库存")
    def release(self, tx: TxContext) -> None:
        if self.status != "draft":
            raise InvariantError(f"生产工单 {self.wo_id} 仅草稿状态可下达", code="WO_NOT_DRAFT")
        recipe = tx.require(ProductionRecipe, self.recipe_id)
        if recipe.status != "active":
            raise InvariantError(f"配方 {recipe.recipe_id} 已停用，禁止下达工单", code="RECIPE_INACTIVE")
        site = tx.require(StorageSite, self.site_id)
        if site.status != "active":
            raise InvariantError(f"仓库 {site.site_id} 已停用", code="SITE_INACTIVE")
        if self.recipe_kind == "manufacturing" and self.planned_input_qty > Decimal("0"):
            bal_in = _get_or_init_stock(tx, self.site_id, self.planned_input_sku)
            avail = bal_in.on_hand_qty - bal_in.reserved_qty
            if avail < self.planned_input_qty:
                raise InvariantError(
                    f"原料 {self.planned_input_sku} 可用库存 ({avail}) 不足工单需求 ({self.planned_input_qty})",
                    code="INSUFFICIENT_RAW_MATERIAL",
                )
            bal_in.reserved_qty = bal_in.reserved_qty + self.planned_input_qty
        self.status = "released"

    @action(roles=("ProductionPlanner", "admin"), description="报工完工：核验实投工时、核销原料并产出成品入库")
    def complete(self, tx: TxContext, labor_hours: Decimal) -> None:
        if self.status != "released":
            raise InvariantError(f"生产工单 {self.wo_id} 仅已下达状态可完工入库", code="WO_NOT_RELEASED")
        if labor_hours < self.required_labor_hours:
            raise InvariantError(
                f"实投工时 ({labor_hours}) 低于配方标准需求 ({self.required_labor_hours})，禁止虚报产出",
                code="INSUFFICIENT_LABOR_HOURS",
            )
        if self.recipe_kind == "manufacturing" and self.planned_input_qty > Decimal("0"):
            bal_in = _get_or_init_stock(tx, self.site_id, self.planned_input_sku)
            bal_in.reserved_qty = bal_in.reserved_qty - self.planned_input_qty
            bal_in.on_hand_qty = bal_in.on_hand_qty - self.planned_input_qty
        bal_out = _get_or_init_stock(tx, self.site_id, self.planned_output_sku)
        bal_out.on_hand_qty = bal_out.on_hand_qty + self.planned_output_qty
        self.logged_labor_hours = labor_hours
        self.status = "completed"

    @action(roles=("ProductionPlanner", "admin"), description="取消未完工生产工单并释放原料预占")
    def cancel(self, tx: TxContext, reason: str = "") -> None:
        if self.status not in ("draft", "released"):
            raise InvariantError(f"生产工单 {self.wo_id} 当前状态不可取消", code="WO_CANNOT_CANCEL")
        if self.status == "released" and self.recipe_kind == "manufacturing" and self.planned_input_qty > Decimal("0"):
            bal_in = _get_or_init_stock(tx, self.site_id, self.planned_input_sku)
            bal_in.reserved_qty = bal_in.reserved_qty - self.planned_input_qty
        if reason:
            self.remark = f"{self.remark} [取消:{reason}]".strip()
        self.status = "cancelled"


@mod_prod.invariant(
    code="STD_RECIPE_PHYSICAL_VALIDITY",
    description="生产配方产出与标准工时必须大于零，制造配方必须指定不同编码的正数原料投入",
)
def inv_recipe_physical_validity(ctx: ReadContext) -> None:
    for r in ctx.query(ProductionRecipe):
        if r.recipe_kind not in _RECIPE_KINDS:
            raise InvariantError(f"配方 {r.recipe_id} 类型非法: {r.recipe_kind!r}", code="INVALID_RECIPE_KIND")
        if r.output_qty_per_batch <= Decimal("0") or r.labor_hours_per_batch <= Decimal("0"):
            raise InvariantError(f"配方 {r.recipe_id} 产出与工时必须大于零（禁止无投入凭空产货）", code="INVALID_RECIPE_PARAMS")
        if r.input_qty_per_batch < Decimal("0"):
            raise InvariantError(f"配方 {r.recipe_id} 原料投入不可为负", code="NEGATIVE_RECIPE_INPUT")
        if r.recipe_kind == "manufacturing":
            if not r.input_sku or r.input_qty_per_batch <= Decimal("0") or r.input_sku == r.output_sku:
                raise InvariantError(
                    f"制造配方 {r.recipe_id} 必须指定与成品不同的正数原料投入",
                    code="INVALID_MANUFACTURING_BOM",
                )


@mod_prod.invariant(
    code="STD_WORK_ORDER_INTEGRITY",
    description="已完工生产工单的实际验收工时不得低于标准工时需求",
)
def inv_work_order_integrity(ctx: ReadContext) -> None:
    for wo in ctx.query(ProductionWorkOrder):
        if wo.batches <= Decimal("0") or wo.planned_output_qty <= Decimal("0") or wo.required_labor_hours <= Decimal("0"):
            raise InvariantError(f"工单 {wo.wo_id} 批次、产出与需求工时必须大于零", code="INVALID_WO_QTY")
        if wo.status == "completed" and wo.logged_labor_hours < wo.required_labor_hours:
            raise InvariantError(f"完工工单 {wo.wo_id} 工时不足，违反投入产出守恒", code="WO_LABOR_SHORTFALL")


@mod_prod.service
class ProductionControlService(Service):
    """生产计划与配方治理服务"""

    @op(roles=("ProductionPlanner", "admin"), description="登记初级采集或制造 BOM 标准配方")
    def define_recipe(
        self,
        tx: TxContext,
        recipe_id: str,
        name: str,
        output_sku: Ref[CatalogItem],
        output_qty_per_batch: Decimal,
        labor_hours_per_batch: Decimal,
        recipe_kind: str = "manufacturing",
        input_sku: str = "",
        input_qty_per_batch: Decimal = Decimal("0"),
    ) -> str:
        tx.require(CatalogItem, output_sku)
        if recipe_kind == "manufacturing" and input_sku:
            tx.require(CatalogItem, input_sku)
        tx.add(
            ProductionRecipe(
                recipe_id=recipe_id,
                name=name,
                recipe_kind=recipe_kind,
                input_sku=input_sku,
                input_qty_per_batch=input_qty_per_batch,
                output_sku=output_sku,
                output_qty_per_batch=output_qty_per_batch,
                labor_hours_per_batch=labor_hours_per_batch,
                status="active",
            )
        )
        return recipe_id

    @op(roles=("ProductionPlanner", "admin"), description="按配方创建生产工单草稿")
    def create_work_order(
        self,
        tx: TxContext,
        wo_id: str,
        recipe_id: Ref[ProductionRecipe],
        site_id: Ref[StorageSite],
        batches: Decimal,
        remark: str = "",
    ) -> str:
        recipe = tx.require(ProductionRecipe, recipe_id)
        tx.require(StorageSite, site_id)
        if batches <= Decimal("0"):
            raise InvariantError("生产批次数必须大于零", code="INVALID_BATCH_COUNT")
        tx.add(
            ProductionWorkOrder(
                wo_id=wo_id,
                recipe_id=recipe_id,
                site_id=site_id,
                batches=batches,
                recipe_kind=recipe.recipe_kind,
                planned_input_sku=recipe.input_sku,
                planned_input_qty=recipe.input_qty_per_batch * batches,
                planned_output_sku=recipe.output_sku,
                planned_output_qty=recipe.output_qty_per_batch * batches,
                required_labor_hours=recipe.labor_hours_per_batch * batches,
                logged_labor_hours=Decimal("0"),
                remark=remark,
                status="draft",
            )
        )
        return wo_id


@mod_prod.role
class ProductionPlanner(Role):
    """生产计划员：负责维护 BOM 配方、下达生产工单、锁定原料与核验工时完工入库。"""

    allowed_actions = (
        ProductionControlService.define_recipe,
        ProductionRecipe.disable,
        ProductionRecipe.enable,
        ProductionRecipe.archive,
        ProductionControlService.create_work_order,
        ProductionWorkOrder.release,
        ProductionWorkOrder.complete,
        ProductionWorkOrder.cancel,
    )

    @sop(trigger="收到补货生产计划或初级资源产出指令")
    def run_production_cycle(self) -> str:
        """核验配方与原料库存后下达工单，待实投工时达标后原子扣料并产出成品入库。"""
        return "核验配方与原料库存后下达工单，工时达标后原子扣料完工入库。"


production_bom.flow(
    "production_flow",
    title="生产配方与工单价值转化主流程",
    description="BOM 配方维护、生产工单下达锁料、工时核验与原料转化成品入库闭环",
    entities=(ProductionRecipe, ProductionWorkOrder, SiteStockBalance),
    roles=(ProductionPlanner,),
)

__all__ = [
    "production_bom",
    "ProductionRecipe",
    "ProductionWorkOrder",
    "ProductionControlService",
    "ProductionPlanner",
]
