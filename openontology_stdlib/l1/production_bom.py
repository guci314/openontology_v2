"""OpenOntology Standard Library — L1 Production & Value Transformation Pack (``production_bom``).

Extends ``inventory_ledger`` monotonically (diamond-safe). Provides real economic
value transformation so virtual societies can generate primary resources and transform
raw materials + labor into finished goods instead of zero-sum inventory shuffling:
* ``ProductionRecipe``    -- Governed BOM or primary extraction recipe (always requires >0 labor)
* ``ProductionWorkOrder`` -- Reserves input materials on release; atomically consumes inputs
  + logs verified labor hours + mints finished output into ``SiteStockBalance`` on completion
"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Any, ClassVar

from openontology import (
    Actor,
    AgentInterface,
    Entity,
    InvariantError,
    Ontology,
    ReadContext,
    Ref,
    Role,
    Service,
    TxContext,
    WorkItem,
    action,
    field,
    op,
    skill,
    sop,
)
from .inventory_ledger import SiteStockBalance, _get_or_init_stock, inventory_ledger
from .party_catalog import CashAccount, CatalogItem, StorageSite

_RECIPE_KINDS = ("extraction", "manufacturing")


def _q2(val: Decimal) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _q4(val: Decimal) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


class ProductionPlantManagerOrgan(AgentInterface):
    """厂长/生产总监超额报废审批终端"""

    @skill
    def review_scrap_variance(self) -> str: ...


production_bom = Ontology(
    "std_production_bom",
    description="标准生产与价值转化（BOM）：初级资源产出、配方工单领料预占与投入产出守恒完工入库",
    extends=(inventory_ledger,),
)
production_bom.use(ProductionPlantManagerOrgan, trust="organ")

mod_prod = production_bom.module(
    "production",
    label="生产制造与价值转化",
    description="标准物料配方 BOM、生产工单下达领料、工时投入与成品完工入库闭环",
)


@mod_prod.entity
class ProductionScrapWorkItem(WorkItem):
    """生产超额报废特批待办（报废率超过配方上限时自动派发）"""

    wo_id: str = field(index=True, description="生产工单号")
    output_id: str = field(index=True, description="产出报工单号")


@mod_prod.entity(kind="master", archetype="spec")
class ProductionRecipe(Entity):
    """标准生产配方（BOM）：定义初级资源采集或制造加工的投入产出比例、报废上限与法定工时消耗。"""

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
    max_scrap_ratio: Decimal = field(default=Decimal("0.05"), description="允许最大正常报废率上限")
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
    consumed_input_qty: Decimal = field(default=Decimal("0"), description="已逐笔核销的计划原料数量")
    issued_material_cost: Decimal = field(default=Decimal("0.00"), description="累计领料投入成本")
    absorbed_output_cost: Decimal = field(default=Decimal("0.00"), description="累计产出吸收成本")
    good_output_qty: Decimal = field(default=Decimal("0"), description="累计入库良品产出数量")
    scrap_output_qty: Decimal = field(default=Decimal("0"), description="累计确认报废数量")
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
            rem_input = max(Decimal("0"), self.planned_input_qty - self.consumed_input_qty)
            if rem_input > Decimal("0"):
                bal_in = _get_or_init_stock(tx, self.site_id, self.planned_input_sku)
                bal_in.reserved_qty = bal_in.reserved_qty - rem_input
                bal_in.on_hand_qty = bal_in.on_hand_qty - rem_input
                self.consumed_input_qty = self.consumed_input_qty + rem_input
        rem_output = max(Decimal("0"), self.planned_output_qty - self.good_output_qty)
        if rem_output > Decimal("0"):
            bal_out = _get_or_init_stock(tx, self.site_id, self.planned_output_sku)
            bal_out.on_hand_qty = bal_out.on_hand_qty + rem_output
            self.good_output_qty = self.good_output_qty + rem_output
        self.logged_labor_hours = labor_hours
        self.status = "completed"

    @action(roles=("ProductionPlanner", "admin"), description="取消未完工生产工单并释放原料预占")
    def cancel(self, tx: TxContext, reason: str = "") -> None:
        if self.status not in ("draft", "released"):
            raise InvariantError(f"生产工单 {self.wo_id} 当前状态不可取消", code="WO_CANNOT_CANCEL")
        if self.issued_material_cost > Decimal("0.00") or self.consumed_input_qty > Decimal("0"):
            raise InvariantError(
                f"生产工单 {self.wo_id} 已发生实际领料投入（成本 {self.issued_material_cost}），禁止直接取消",
                code="CANNOT_CANCEL_ISSUED_WO",
            )
        if self.status == "released" and self.recipe_kind == "manufacturing" and self.planned_input_qty > Decimal("0"):
            bal_in = _get_or_init_stock(tx, self.site_id, self.planned_input_sku)
            bal_in.reserved_qty = bal_in.reserved_qty - self.planned_input_qty
        if reason:
            self.remark = f"{self.remark} [取消:{reason}]".strip()
        self.status = "cancelled"


@mod_prod.entity(kind="document")
class MaterialConsumptionDoc(Entity):
    """工单领料消耗凭证：记录实际领用物料数量与投入成本，构成产出成本守恒上界。"""

    consumption_id: str = field(primary_key=True, description="领料消耗单号")
    wo_id: Ref[ProductionWorkOrder] = field(index=True, description="所属生产工单")
    sku_code: Ref[CatalogItem] = field(index=True, description="领用物料编码")
    qty: Decimal = field(description="本次领用数量")
    unit_cost: Decimal = field(description="领用单位成本")
    total_cost: Decimal = field(description="本次领用总成本")
    remark: str = field(default="", description="领料说明")


@mod_prod.entity(kind="document")
class ProductionOutputDoc(Entity):
    """工单产出报工凭证：核验良品/报废数量、成本守恒上界与超额报废审批门禁。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "pending_scrap_approval": ("recorded", "rejected"),
        "recorded": (),
        "rejected": (),
    }

    output_id: str = field(primary_key=True, description="产出报工单号")
    wo_id: Ref[ProductionWorkOrder] = field(index=True, description="所属生产工单")
    output_sku: Ref[CatalogItem] = field(index=True, description="产出商品编码")
    good_qty: Decimal = field(description="良品产出数量")
    scrap_qty: Decimal = field(default=Decimal("0"), description="报废数量")
    absorbed_cost: Decimal = field(description="本批次吸收生产成本")
    scrap_ratio: Decimal = field(default=Decimal("0"), description="本次报废率")
    max_scrap_ratio: Decimal = field(default=Decimal("0.05"), description="配方报废率红线")
    approval_comment: str = field(default="", description="报废审批意见")
    status: str = field(default="recorded", index=True, description="产出单状态")

    @action(roles=("ProductionPlanner", "admin"), description="审批超额报废产出偏差并决定是否入库吸纳成本")
    def approve_scrap_variance(self, tx: TxContext, actor: Actor, approved: bool, comment: str = "") -> None:
        if self.status != "pending_scrap_approval":
            raise InvariantError(f"产出单 {self.output_id} 不处于超额报废待审批状态", code="OUTPUT_NOT_PENDING_SCRAP")
        wi = tx.get(ProductionScrapWorkItem, f"WI-PROD-SCRAP-{self.output_id}")
        if approved:
            wo = tx.require(ProductionWorkOrder, self.wo_id)
            if wo.status != "released":
                raise InvariantError(f"生产工单 {wo.wo_id} 非已下达状态，无法入账产出", code="WO_NOT_RELEASED")
            next_absorbed = _q2(wo.absorbed_output_cost + self.absorbed_cost)
            if next_absorbed > _q2(wo.issued_material_cost):
                raise InvariantError(
                    f"产出累计吸收成本 ({next_absorbed}) 超过工单已领料投入成本 ({wo.issued_material_cost})，违反成本守恒",
                    code="COST_CONSERVATION_VIOLATION",
                )
            wo.absorbed_output_cost = next_absorbed
            wo.good_output_qty = wo.good_output_qty + self.good_qty
            wo.scrap_output_qty = wo.scrap_output_qty + self.scrap_qty
            if self.good_qty > Decimal("0"):
                bal_out = _get_or_init_stock(tx, wo.site_id, self.output_sku)
                bal_out.on_hand_qty = bal_out.on_hand_qty + self.good_qty
            self.approval_comment = comment or "同意超额报废核销入库"
            self.status = "recorded"
            if wi is not None:
                wi.status = "COMPLETED"
        else:
            self.approval_comment = comment or "驳回超额报废报工"
            self.status = "rejected"
            if wi is not None:
                wi.status = "REJECTED"


@mod_prod.entity(kind="document")
class CapexUpgradeDoc(Entity):
    """企业研发技改与生产力升级单：耗用企业留存现金对生产配方实施工艺革新，永久降低单位批次标准工时。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "draft": ("applied", "cancelled"),
        "applied": (),
        "cancelled": (),
    }

    upgrade_id: str = field(primary_key=True, description="技改升级单号")
    recipe_id: Ref[ProductionRecipe] = field(index=True, description="目标生产配方")
    account_id: Ref[CashAccount] = field(index=True, description="技改投入资金账户")
    investment_amount: Decimal = field(description="研发技改投入金额")
    labor_reduction_ratio: Decimal = field(default=Decimal("0.15"), description="单位批次工时降幅比例")
    min_labor_floor: Decimal = field(default=Decimal("0.25"), description="物理最低标准工时下限")
    labor_before: Decimal = field(default=Decimal("0"), description="技改前每批次标准工时")
    labor_after: Decimal = field(default=Decimal("0"), description="技改后每批次标准工时")
    remark: str = field(default="", description="技改说明")
    status: str = field(default="draft", index=True, description="技改单状态")

    @action(roles=("ProductionPlanner", "admin"), description="执行研发技改扣款并升级生产配方单位工时效率")
    def apply_upgrade(self, tx: TxContext) -> None:
        if self.status != "draft":
            raise InvariantError(f"技改单 {self.upgrade_id} 仅草稿状态可执行", code="CAPEX_NOT_DRAFT")
        recipe = tx.require(ProductionRecipe, self.recipe_id)
        if recipe.status != "active":
            raise InvariantError(f"配方 {recipe.recipe_id} 非启用状态，禁止技改", code="RECIPE_INACTIVE")
        acct = tx.require(CashAccount, self.account_id)
        if acct.status != "active":
            raise InvariantError(f"资金账户 {acct.account_id} 非启用状态", code="ACCOUNT_INACTIVE")
        cost = _q2(self.investment_amount)
        if acct.balance < cost:
            raise InvariantError(
                f"资金账户余额 ({acct.balance}) 不足支付研发技改投入 ({cost})",
                code="INSUFFICIENT_CAPEX_FUNDS",
            )
        new_labor = max(
            _q4(self.min_labor_floor),
            _q4(recipe.labor_hours_per_batch * (Decimal("1") - self.labor_reduction_ratio)),
        )
        if new_labor >= recipe.labor_hours_per_batch:
            raise InvariantError(
                f"配方 {recipe.recipe_id} 已达物理工时效率下限 ({self.min_labor_floor})，无需重复技改",
                code="CAPEX_AT_PHYSICAL_FLOOR",
            )
        acct.balance = _q2(acct.balance - cost)
        self.labor_before = recipe.labor_hours_per_batch
        self.labor_after = new_labor
        recipe.labor_hours_per_batch = new_labor
        self.status = "applied"

    @action(roles=("ProductionPlanner", "admin"), description="取消尚未执行的技改草稿")
    def cancel(self, reason: str = "") -> None:
        if self.status != "draft":
            raise InvariantError(f"技改单 {self.upgrade_id} 仅草稿状态可取消", code="CAPEX_CANNOT_CANCEL")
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
        if r.max_scrap_ratio < Decimal("0") or r.max_scrap_ratio >= Decimal("1"):
            raise InvariantError(
                f"配方 {r.recipe_id} 允许报废率上限必须在 [0, 1) 区间内",
                code="INVALID_MAX_SCRAP_RATIO",
            )
        if r.recipe_kind == "manufacturing":
            if not r.input_sku or r.input_qty_per_batch <= Decimal("0") or r.input_sku == r.output_sku:
                raise InvariantError(
                    f"制造配方 {r.recipe_id} 必须指定与成品不同的正数原料投入",
                    code="INVALID_MANUFACTURING_BOM",
                )


@mod_prod.invariant(
    code="STD_WORK_ORDER_INTEGRITY",
    description="生产工单工时、成本守恒（吸收成本不超领料成本）与领料产出凭证金额数量必须合法",
)
def inv_work_order_integrity(ctx: ReadContext) -> None:
    for wo in ctx.query(ProductionWorkOrder):
        if wo.batches <= Decimal("0") or wo.planned_output_qty <= Decimal("0") or wo.required_labor_hours <= Decimal("0"):
            raise InvariantError(f"工单 {wo.wo_id} 批次、产出与需求工时必须大于零", code="INVALID_WO_QTY")
        if wo.issued_material_cost < Decimal("0.00") or wo.absorbed_output_cost < Decimal("0.00"):
            raise InvariantError(f"工单 {wo.wo_id} 领料或吸收成本不可为负", code="NEGATIVE_WO_COST")
        if wo.absorbed_output_cost > wo.issued_material_cost:
            raise InvariantError(
                f"工单 {wo.wo_id} 吸收成本 ({wo.absorbed_output_cost}) 超过已领料投入成本 ({wo.issued_material_cost})",
                code="COST_CONSERVATION_VIOLATION",
            )
        if wo.status == "completed" and wo.logged_labor_hours < wo.required_labor_hours:
            raise InvariantError(f"完工工单 {wo.wo_id} 工时不足，违反投入产出守恒", code="WO_LABOR_SHORTFALL")
    for doc in ctx.query(MaterialConsumptionDoc):
        if doc.qty <= Decimal("0") or doc.unit_cost < Decimal("0.00") or doc.total_cost != _q2(doc.qty * doc.unit_cost):
            raise InvariantError(f"领料单 {doc.consumption_id} 数量或成本核算不一致", code="INVALID_CONSUMPTION_DOC")
    for out in ctx.query(ProductionOutputDoc):
        if out.good_qty < Decimal("0") or out.scrap_qty < Decimal("0") or (out.good_qty + out.scrap_qty) <= Decimal("0"):
            raise InvariantError(f"产出单 {out.output_id} 良品与报废合计必须大于零", code="INVALID_OUTPUT_QTY")
        if out.absorbed_cost < Decimal("0.00"):
            raise InvariantError(f"产出单 {out.output_id} 吸收成本不可为负", code="NEGATIVE_ABSORBED_COST")


@mod_prod.invariant(
    code="STD_CAPEX_UPGRADE_VALIDITY",
    description="研发技改投入金额、工时降幅与物理下限必须合法，已生效技改必须实质性降低每批次标准工时",
)
def inv_capex_upgrade_validity(ctx: ReadContext) -> None:
    for cap in ctx.query(CapexUpgradeDoc):
        if cap.investment_amount <= Decimal("0.00"):
            raise InvariantError(f"技改单 {cap.upgrade_id} 投入金额必须大于零", code="INVALID_CAPEX_AMOUNT")
        if cap.labor_reduction_ratio <= Decimal("0") or cap.labor_reduction_ratio >= Decimal("0.80"):
            raise InvariantError(
                f"技改单 {cap.upgrade_id} 工时降幅比例必须在 (0, 0.80) 区间内",
                code="INVALID_CAPEX_RATIO",
            )
        if cap.min_labor_floor <= Decimal("0"):
            raise InvariantError(f"技改单 {cap.upgrade_id} 物理最低工时下限必须大于零", code="INVALID_CAPEX_FLOOR")
        if cap.status == "applied":
            if cap.labor_after >= cap.labor_before or cap.labor_after < cap.min_labor_floor:
                raise InvariantError(
                    f"已生效技改单 {cap.upgrade_id} 工时变化异常 ({cap.labor_before} -> {cap.labor_after})",
                    code="INVALID_APPLIED_CAPEX_DELTA",
                )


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
        max_scrap_ratio: Decimal = Decimal("0.05"),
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
                max_scrap_ratio=max_scrap_ratio,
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

    @op(roles=("ProductionPlanner", "admin"), description="登记生产工单实际领料消耗并累计投入成本")
    def record_material_consumption(
        self,
        tx: TxContext,
        consumption_id: str,
        wo_id: Ref[ProductionWorkOrder],
        sku_code: Ref[CatalogItem],
        qty: Decimal,
        unit_cost: Decimal,
        remark: str = "",
    ) -> str:
        wo = tx.require(ProductionWorkOrder, wo_id)
        if wo.status != "released":
            raise InvariantError(f"生产工单 {wo.wo_id} 仅已下达状态可登记领料消耗", code="WO_NOT_RELEASED")
        tx.require(CatalogItem, sku_code)
        if qty <= Decimal("0") or unit_cost < Decimal("0.00"):
            raise InvariantError("领料数量必须大于零且单位成本不可为负", code="INVALID_CONSUMPTION_INPUT")
        bal = _get_or_init_stock(tx, wo.site_id, sku_code)
        if wo.recipe_kind == "manufacturing" and sku_code == wo.planned_input_sku:
            rem_reserved = max(Decimal("0"), wo.planned_input_qty - wo.consumed_input_qty)
            from_reserved = min(qty, rem_reserved)
            extra_unreserved = qty - from_reserved
            if bal.on_hand_qty < qty or (bal.on_hand_qty - bal.reserved_qty) < extra_unreserved:
                raise InvariantError(
                    f"原料 {sku_code} 仓库可用库存不足以完成本次领料 ({qty})",
                    code="INSUFFICIENT_RAW_MATERIAL",
                )
            bal.reserved_qty = bal.reserved_qty - from_reserved
            bal.on_hand_qty = bal.on_hand_qty - qty
            wo.consumed_input_qty = wo.consumed_input_qty + qty
        else:
            avail = bal.on_hand_qty - bal.reserved_qty
            if avail < qty:
                raise InvariantError(
                    f"辅料 {sku_code} 可用库存 ({avail}) 不足本次领料 ({qty})",
                    code="INSUFFICIENT_RAW_MATERIAL",
                )
            bal.on_hand_qty = bal.on_hand_qty - qty
        total_cost = _q2(qty * unit_cost)
        wo.issued_material_cost = _q2(wo.issued_material_cost + total_cost)
        tx.add(
            MaterialConsumptionDoc(
                consumption_id=consumption_id,
                wo_id=wo_id,
                sku_code=sku_code,
                qty=qty,
                unit_cost=_q2(unit_cost),
                total_cost=total_cost,
                remark=remark,
            )
        )
        return consumption_id

    @op(roles=("ProductionPlanner", "admin"), description="登记生产工单产出报工：校验成本守恒与报废率红线")
    def record_production_output(
        self,
        tx: TxContext,
        actor: Actor,
        output_id: str,
        wo_id: Ref[ProductionWorkOrder],
        good_qty: Decimal,
        absorbed_cost: Decimal,
        scrap_qty: Decimal = Decimal("0"),
        reason: str = "",
    ) -> str:
        wo = tx.require(ProductionWorkOrder, wo_id)
        if wo.status != "released":
            raise InvariantError(f"生产工单 {wo.wo_id} 仅已下达状态可登记产出", code="WO_NOT_RELEASED")
        recipe = tx.require(ProductionRecipe, wo.recipe_id)
        if good_qty < Decimal("0") or scrap_qty < Decimal("0") or (good_qty + scrap_qty) <= Decimal("0"):
            raise InvariantError("良品数量与报废数量合计必须大于零且均不可为负", code="INVALID_OUTPUT_QTY")
        cost_q = _q2(absorbed_cost)
        if cost_q < Decimal("0.00"):
            raise InvariantError("本批次吸收成本不可为负", code="NEGATIVE_ABSORBED_COST")
        next_absorbed = _q2(wo.absorbed_output_cost + cost_q)
        if next_absorbed > _q2(wo.issued_material_cost):
            raise InvariantError(
                f"产出累计吸收成本 ({next_absorbed}) 超过工单已领料投入成本 ({wo.issued_material_cost})，违反成本守恒",
                code="COST_CONSERVATION_VIOLATION",
            )
        scrap_ratio = _q4(scrap_qty / (good_qty + scrap_qty))
        if scrap_ratio > recipe.max_scrap_ratio:
            tx.add(
                ProductionOutputDoc(
                    output_id=output_id,
                    wo_id=wo_id,
                    output_sku=wo.planned_output_sku,
                    good_qty=good_qty,
                    scrap_qty=scrap_qty,
                    absorbed_cost=cost_q,
                    scrap_ratio=scrap_ratio,
                    max_scrap_ratio=recipe.max_scrap_ratio,
                    status="pending_scrap_approval",
                )
            )
            tx.add(
                ProductionScrapWorkItem(
                    item_id=f"WI-PROD-SCRAP-{output_id}",
                    wo_id=wo.wo_id,
                    output_id=output_id,
                    from_role=actor.role,
                    reply_role="ProductionPlanner",
                    to_target="ProductionPlantManagerOrgan",
                    operation="review_scrap_variance",
                    summary=f"【超额报废审批】工单 {wo.wo_id} · 报废率 {scrap_ratio} 超过上限 {recipe.max_scrap_ratio}",
                    payload={
                        "wo_id": wo.wo_id,
                        "output_id": output_id,
                        "good_qty": str(good_qty),
                        "scrap_qty": str(scrap_qty),
                        "scrap_ratio": str(scrap_ratio),
                        "max_scrap_ratio": str(recipe.max_scrap_ratio),
                        "reason": reason or "报废率超限待厂长特批",
                    },
                )
            )
            return output_id

        wo.absorbed_output_cost = next_absorbed
        wo.good_output_qty = wo.good_output_qty + good_qty
        wo.scrap_output_qty = wo.scrap_output_qty + scrap_qty
        if good_qty > Decimal("0"):
            bal_out = _get_or_init_stock(tx, wo.site_id, wo.planned_output_sku)
            bal_out.on_hand_qty = bal_out.on_hand_qty + good_qty
        tx.add(
            ProductionOutputDoc(
                output_id=output_id,
                wo_id=wo_id,
                output_sku=wo.planned_output_sku,
                good_qty=good_qty,
                scrap_qty=scrap_qty,
                absorbed_cost=cost_q,
                scrap_ratio=scrap_ratio,
                max_scrap_ratio=recipe.max_scrap_ratio,
                status="recorded",
            )
        )
        return output_id

    @op(roles=("ProductionPlanner", "admin"), readonly=True, description="只读诊断工单投入产出成本守恒与综合报废率")
    def diagnose_work_order_conservation(self, ctx: ReadContext, wo_id: Ref[ProductionWorkOrder]) -> dict[str, Any]:
        wo = ctx.require(ProductionWorkOrder, wo_id)
        cons_docs = [d for d in ctx.query(MaterialConsumptionDoc) if d.wo_id == wo.wo_id]
        out_docs = [d for d in ctx.query(ProductionOutputDoc) if d.wo_id == wo.wo_id]
        total_out = wo.good_output_qty + wo.scrap_output_qty
        overall_scrap = _q4(wo.scrap_output_qty / total_out) if total_out > Decimal("0") else Decimal("0.0000")
        return {
            "wo_id": wo.wo_id,
            "status": wo.status,
            "issued_material_cost": str(wo.issued_material_cost),
            "absorbed_output_cost": str(wo.absorbed_output_cost),
            "wip_unabsorbed_cost": str(_q2(wo.issued_material_cost - wo.absorbed_output_cost)),
            "good_output_qty": str(wo.good_output_qty),
            "scrap_output_qty": str(wo.scrap_output_qty),
            "overall_scrap_ratio": str(overall_scrap),
            "cost_conserved": wo.absorbed_output_cost <= wo.issued_material_cost,
            "consumption_doc_count": len(cons_docs),
            "output_doc_count": len(out_docs),
        }

    @op(roles=("ProductionPlanner", "admin"), description="创建企业研发技改与生产配方升级单草稿")
    def create_capex_upgrade(
        self,
        tx: TxContext,
        upgrade_id: str,
        recipe_id: Ref[ProductionRecipe],
        account_id: Ref[CashAccount],
        investment_amount: Decimal,
        labor_reduction_ratio: Decimal = Decimal("0.15"),
        min_labor_floor: Decimal = Decimal("0.25"),
        remark: str = "",
    ) -> str:
        tx.require(ProductionRecipe, recipe_id)
        tx.require(CashAccount, account_id)
        tx.add(
            CapexUpgradeDoc(
                upgrade_id=upgrade_id,
                recipe_id=recipe_id,
                account_id=account_id,
                investment_amount=_q2(investment_amount),
                labor_reduction_ratio=labor_reduction_ratio,
                min_labor_floor=min_labor_floor,
                remark=remark,
                status="draft",
            )
        )
        return upgrade_id


@mod_prod.role
class ProductionPlanner(Role):
    """生产计划员：负责维护 BOM 配方、下达生产工单、锁定原料、核验工时完工入库与执行研发技改。"""

    allowed_actions = (
        ProductionControlService.define_recipe,
        ProductionRecipe.disable,
        ProductionRecipe.enable,
        ProductionRecipe.archive,
        ProductionControlService.create_work_order,
        ProductionWorkOrder.release,
        ProductionControlService.record_material_consumption,
        ProductionControlService.record_production_output,
        ProductionOutputDoc.approve_scrap_variance,
        ProductionWorkOrder.complete,
        ProductionWorkOrder.cancel,
        ProductionControlService.create_capex_upgrade,
        CapexUpgradeDoc.apply_upgrade,
        CapexUpgradeDoc.cancel,
    )
    can_delegate_to = ("ProductionPlantManagerOrgan",)

    @sop(trigger="收到补货生产计划、初级资源产出或产线研发技改指令")
    def run_production_cycle(self) -> str:
        """核验配方与原料库存后下达工单，逐笔领料消耗并按成本守恒与报废率红线报工入库，超额报废须厂长审批；必要时执行研发技改。"""
        return "核验配方与原料库存后下达工单，严守领料成本守恒与报废率上限完成产出入库，或审批落地研发技改升级。"


production_bom.flow(
    "production_flow",
    title="生产配方、领料成本守恒、产出报废治理与技改主流程",
    description="BOM 配方维护、工单下达锁料、领料消耗核算、良品/报废报工审批、完工入库与技改升级闭环",
    entities=(
        ProductionRecipe,
        ProductionWorkOrder,
        MaterialConsumptionDoc,
        ProductionOutputDoc,
        CapexUpgradeDoc,
        SiteStockBalance,
    ),
    work_items=(ProductionScrapWorkItem,),
    roles=(ProductionPlanner,),
)

__all__ = [
    "production_bom",
    "ProductionPlantManagerOrgan",
    "ProductionScrapWorkItem",
    "ProductionRecipe",
    "ProductionWorkOrder",
    "MaterialConsumptionDoc",
    "ProductionOutputDoc",
    "CapexUpgradeDoc",
    "ProductionControlService",
    "ProductionPlanner",
]
