"""OpenOntology Standard Library — L1 Intertemporal Capital Formation & Depreciation Pack (``capital_formation``).

Pure PIM (ZERO SQLAlchemy / ZERO Runtime coupling) implementing RFC-0008 §3.3:
* ``FixedCapacityAsset``  -- Concrete physical production capacity (``archetype="asset"``,
  ``satisfies=CatalogItem``) with multi-period depreciation, fixed sunk cost, marginal labor,
  and parametrizable agency efficiency factor ``soe_efficiency_factor`` in ``(0, 1]``.
* ``CapexInvestmentOrder``-- Governed CapEx expansion order linked to capacity accumulation.
"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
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
    field,
    op,
    sop,
)
from .party_catalog import CatalogItem, party_catalog


def _q2(val: Decimal | int | float) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _q4(val: Decimal | int | float) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


capital_formation = Ontology(
    "std_capital_formation",
    description="标准跨期产能投资与折旧（Capital Formation）：固定产能资产、跨期折旧、自然垄断沉没成本与代理效率参数化",
    extends=(party_catalog,),
)

mod_capf = capital_formation.module(
    "capital_formation",
    label="跨期固定产能与折旧",
    description="企业固定产能资产投资、多期折旧损耗、沉没成本核算与报废处置闭环",
)


@mod_capf.entity(kind="master", archetype="asset", satisfies=CatalogItem)
class FixedCapacityAsset(Entity):
    """固定生产产能物理资产：决定企业单期最大实物产出上限，逐期折旧并承载行业固定沉没成本。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "operating": ("impaired", "scrapped"),
        "impaired": ("operating", "scrapped"),
        "scrapped": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "operating": "正常运转",
        "impaired": "减值停摆",
        "scrapped": "已报废清算",
    }

    asset_id: str = field(primary_key=True, description="产能资产编号")
    owner_org: str = field(index=True, description="归属企业编号")
    sector: str = field(index=True, description="所属行业")
    output_sku: Ref[CatalogItem] = field(index=True, description="产出商品规格理念")
    capacity_units: Decimal = field(description="单期最大实物产能上限")
    book_value: Decimal = field(description="固定资产账面净值")
    depreciation_rate: Decimal = field(default=Decimal("0.0500"), description="每期折旧损耗率")
    fixed_sunk_cost_per_period: Decimal = field(default=Decimal("50.00"), description="每期固定运维沉没成本")
    marginal_labor_per_unit: Decimal = field(default=Decimal("1.0000"), description="单位产出标准工时消耗")
    agency_efficiency_factor: Decimal = field(default=Decimal("1.0000"), description="组织治理效率系数 eta in (0, 1]")
    status: str = field(default="operating", index=True, description="产能状态")


@mod_capf.entity(kind="document")
class CapexInvestmentOrder(Entity):
    """固定产能资本开支单（CapEx）：记录企业扩产投入、新增产能与负债融资标记。"""

    capex_id: str = field(primary_key=True, description="扩产单号")
    asset_id: Ref[FixedCapacityAsset] = field(index=True, description="目标产能资产")
    period: int = field(index=True, description="投资周期")
    invested_amount: Decimal = field(description="资本开支金额")
    added_capacity_units: Decimal = field(description="新增产能单位")
    financed_by_debt: bool = field(default=False, description="是否由银行信贷融资")


@capital_formation.invariant(
    code="CAPACITY_ASSET_BOUNDS",
    description="固定产能资产净值与产能不得为负，折旧率与治理效率须在合法区间",
)
def check_capacity_asset_bounds(tx: ReadContext) -> None:
    for a in tx.query(FixedCapacityAsset):
        if a.capacity_units < Decimal("0") or a.book_value < Decimal("0"):
            raise InvariantError(f"产能资产 {a.asset_id} 存在负产能或负账面值", code="CAPACITY_NEGATIVE")
        if a.depreciation_rate < Decimal("0") or a.depreciation_rate > Decimal("1"):
            raise InvariantError(f"产能资产 {a.asset_id} 折旧率越界", code="INVALID_DEPRECIATION")
        if a.agency_efficiency_factor <= Decimal("0") or a.agency_efficiency_factor > Decimal("1"):
            raise InvariantError(f"产能资产 {a.asset_id} 治理效率系数 eta 必须在 (0, 1]", code="INVALID_EFFICIENCY_ETA")


@mod_capf.service
class CapitalFormationService(Service):
    """企业固定产能建账、CapEx 扩产、周期折旧与破产报废服务。"""

    @op(roles=("CapitalAssetManager", "admin"), description="投产登记企业固定产能资产")
    def commission_asset(
        self,
        tx: TxContext,
        asset_id: str,
        owner_org: str,
        sector: str,
        output_sku: Ref[CatalogItem],
        capacity_units: Decimal,
        book_value: Decimal,
        depreciation_rate: Decimal = Decimal("0.0500"),
        fixed_sunk_cost_per_period: Decimal = Decimal("50.00"),
        marginal_labor_per_unit: Decimal = Decimal("1.0000"),
        agency_efficiency_factor: Decimal = Decimal("1.0000"),
    ) -> str:
        tx.require(CatalogItem, output_sku)
        if tx.get(FixedCapacityAsset, asset_id) is not None:
            raise InvariantError(f"产能资产 {asset_id} 已存在", code="ASSET_ALREADY_EXISTS")
        tx.add(
            FixedCapacityAsset(
                asset_id=asset_id,
                owner_org=owner_org,
                sector=sector,
                output_sku=output_sku,
                capacity_units=_q2(capacity_units),
                book_value=_q2(book_value),
                depreciation_rate=_q4(depreciation_rate),
                fixed_sunk_cost_per_period=_q2(fixed_sunk_cost_per_period),
                marginal_labor_per_unit=_q4(marginal_labor_per_unit),
                agency_efficiency_factor=_q4(agency_efficiency_factor),
                status="operating",
            )
        )
        return asset_id

    @op(roles=("CapitalAssetManager", "admin"), description="执行资本开支扩产（CapEx）：新增固定产能并增加账面净值")
    def invest_capacity(
        self,
        tx: TxContext,
        capex_id: str,
        asset_id: Ref[FixedCapacityAsset],
        period: int,
        invested_amount: Decimal,
        added_capacity_units: Decimal,
        financed_by_debt: bool = False,
    ) -> str:
        amt = _q2(invested_amount)
        add_cap = _q2(added_capacity_units)
        if amt <= Decimal("0.00") or add_cap <= Decimal("0.00"):
            raise InvariantError("扩产投入与新增产能必须为正", code="INVALID_CAPEX")
        asset = tx.require(FixedCapacityAsset, asset_id)
        if asset.status == "scrapped":
            raise InvariantError(f"产能资产 {asset_id} 已报废，禁止扩产", code="ASSET_SCRAPPED")
        if asset.status == "impaired":
            asset.status = "operating"
        asset.capacity_units = _q2(asset.capacity_units + add_cap)
        asset.book_value = _q2(asset.book_value + amt)
        tx.add(
            CapexInvestmentOrder(
                capex_id=capex_id,
                asset_id=asset_id,
                period=period,
                invested_amount=amt,
                added_capacity_units=add_cap,
                financed_by_debt=financed_by_debt,
            )
        )
        return capex_id

    @op(roles=("CapitalAssetManager", "admin"), description="计提当期产能折旧损耗并返回折旧金额")
    def depreciate_asset(self, tx: TxContext, asset_id: Ref[FixedCapacityAsset]) -> Decimal:
        asset = tx.require(FixedCapacityAsset, asset_id)
        if asset.status == "scrapped":
            return Decimal("0.00")
        dep_val = _q2(asset.book_value * asset.depreciation_rate)
        dep_cap = _q2(asset.capacity_units * asset.depreciation_rate)
        asset.book_value = max(Decimal("0.00"), _q2(asset.book_value - dep_val))
        asset.capacity_units = max(Decimal("0.00"), _q2(asset.capacity_units - dep_cap))
        if asset.capacity_units == Decimal("0.00"):
            asset.status = "impaired"
        return dep_val

    @op(roles=("CapitalAssetManager", "admin"), description="破产清算报废产能资产并清零剩余产能")
    def scrap_asset(self, tx: TxContext, asset_id: Ref[FixedCapacityAsset]) -> Decimal:
        asset = tx.require(FixedCapacityAsset, asset_id)
        salvage = _q2(asset.book_value * Decimal("0.20"))
        asset.capacity_units = Decimal("0.00")
        asset.book_value = Decimal("0.00")
        asset.status = "scrapped"
        return salvage


@mod_capf.role(label="固定资产与产能经理岗")
class CapitalAssetManager(Role):
    """负责企业跨期产能建账、CapEx 扩产、周期折旧计提与破产资产报废。"""

    allowed_actions = (
        CapitalFormationService.commission_asset,
        CapitalFormationService.invest_capacity,
        CapitalFormationService.depreciate_asset,
        CapitalFormationService.scrap_asset,
    )

    @sop(trigger="每期产能规划、CapEx 扩产审批与折旧计提")
    def manage_capacity(self) -> str:
        """结合产能利用率、利率成本与需求预期决策扩产或自然折旧收缩。"""


__all__ = [
    "capital_formation",
    "FixedCapacityAsset",
    "CapexInvestmentOrder",
    "CapitalFormationService",
    "CapitalAssetManager",
]
