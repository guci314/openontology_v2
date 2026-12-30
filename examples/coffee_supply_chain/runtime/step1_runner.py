"""第一步：基于标准本体论契约 + 中国最小社会（cn_minimal_society）+ L0 物理守恒的精品咖啡三段供应链实验引擎。

严格对齐 ``docs/integration_principles.md``：
1. 三家独立法人企业通过合法 GB 32100 18 位统一社会信用代码（USCC）注册进入官方 L2 ``cn_minimal_society``，
   交易前先经 ``PROTO_ATTESTATION_V1`` 工商存续核验（`party` 刚性制度同一性）；
2. 三家企业通过标准强类型契约完成 0 轮 / 0 Token 确定性级联补货与 1.25:1 BOM 烘焙质量守恒；
3. 同时接入 ``check_federation_physics`` 校验 L0 三条物理守恒律（资金守恒、含 ``PhysicalTransformationCertificate`` 的
   BOM 物理保管权守恒、双边承诺闭环）与 ``cn_tax_bureau`` 中国 13% 增值税申报清分。
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
import tempfile
import time
from typing import Any

from openontology import Actor, Money
from openontology.federation import (
    AssetQuantityTerm,
    BilateralCommitmentView,
    CashPosition,
    CustodyRecord,
    NodePhysicsSnapshot,
    PhysicalLossCertificate,
    PhysicalTransformationCertificate,
    check_federation_physics,
)
from openontology.runtime import SQLiteFederationRelay
from openontology_stdlib.cn_minimal_society import (
    build_cn_minimal_society,
    compute_uscc_check_digit,
    validate_cn_uscc,
)

from ..domain.bank_domain import BankAccount, BankTreasuryService
from .bank_runtime import build_runtime as build_bank_runtime
from ..domain.farm_domain import FarmOperationsService, FarmSalesOrder, GreenBeanLot
from .farm_runtime import FARM_BANK_ACCOUNT, build_runtime as build_farm_runtime
from ..domain.retailer_domain import RetailBeanStock, RetailerSupplyService, RoastedPurchaseOrder
from .retailer_runtime import RETAILER_BANK_ACCOUNT, build_runtime as build_retailer_runtime
from ..domain.roastery_domain import (
    GreenPurchaseOrder,
    ROAST_INPUT_RATIO,
    RoastBatchOrder,
    RoasteryOpsService,
    RoasterySalesOrder,
    RoasteryStock,
)
from .roastery_runtime import ROASTERY_BANK_ACCOUNT, build_runtime as build_roastery_runtime

SKU_GREEN = "GREEN-YN-WASH"
SKU_ROASTED = "ROAST-YN-WASH"


def _make_uscc(prefix17: str) -> str:
    return prefix17 + compute_uscc_check_digit(prefix17)


USCC_FARM = _make_uscc("91530500MA6FARM01")
USCC_ROASTERY = _make_uscc("91530100MA6R0A001")
USCC_RETAILER = _make_uscc("91310101MA1CAFE01")


def run_step1_standard_supply_chain(
    *,
    db_dir: str | Path | None = None,
    demand_roasted_kg: Decimal = Decimal("10.00"),
    cups_to_brew: int = 50,
    settle_cn_vat: bool = True,
) -> dict[str, Any]:
    """执行第一步标准本体论契约三企级联闭环 + cn_minimal_society USCC/税清 + L0 三条物理守恒律终审。"""
    t0 = time.perf_counter()
    assert validate_cn_uscc(USCC_FARM) and validate_cn_uscc(USCC_ROASTERY) and validate_cn_uscc(USCC_RETAILER)

    tmp_ctx: tempfile.TemporaryDirectory[str] | None = None
    if db_dir is not None:
        base = Path(db_dir).expanduser().resolve()
        base.mkdir(parents=True, exist_ok=True)
    else:
        tmp_ctx = tempfile.TemporaryDirectory(prefix="oo_sc_step1_")
        base = Path(tmp_ctx.name)

    relay_path = base / "relay.sqlite3"
    cn_soc = build_cn_minimal_society()
    bank_rt = build_bank_runtime(db_url=f"sqlite:///{base / 'bank.sqlite3'}", relay_db_path=relay_path)
    farm_rt = build_farm_runtime(db_url=f"sqlite:///{base / 'farm.sqlite3'}", relay_db_path=relay_path)
    roast_rt = build_roastery_runtime(db_url=f"sqlite:///{base / 'roastery.sqlite3'}", relay_db_path=relay_path)
    cafe_rt = build_retailer_runtime(db_url=f"sqlite:///{base / 'retailer.sqlite3'}", relay_db_path=relay_path)

    try:
        # 0) 在官方 L2 cn_minimal_society 注册三家独立法人（18 位 GB 32100 USCC + 公共清算账户）
        cn_soc.register_enterprise(
            "sc_bean_farm", uscc=USCC_FARM, entity_name="云南保山云雾咖啡庄园有限公司", initial_cny_balance=Decimal("500.00")
        )
        cn_soc.register_enterprise(
            "sc_coffee_roastery", uscc=USCC_ROASTERY, entity_name="昆明匠心精品咖啡烘焙有限公司", initial_cny_balance=Decimal("1000.00")
        )
        cn_soc.register_enterprise(
            "sc_coffee_retailer", uscc=USCC_RETAILER, entity_name="上海巷口精品咖啡馆有限公司", initial_cny_balance=Decimal("2000.00")
        )
        # 交易前经 PROTO_ATTESTATION_V1 核验上游法人存续资质（刚性 party 同一性）
        att_roast = cn_soc.verify_standing("sc_coffee_retailer", USCC_ROASTERY)
        att_farm = cn_soc.verify_standing("sc_coffee_roastery", USCC_FARM)
        assert att_roast["active"] is True and att_farm["active"] is True

        bank_sdk = bank_rt.osdk(Actor(actor_id="human:clearing_officer", role="ClearingOfficerRole"))
        farm_sdk = farm_rt.osdk(Actor(actor_id="human:farm_manager", role="FarmManagerRole"))
        roast_sdk = roast_rt.osdk(Actor(actor_id="human:roastery_planner", role="RoasteryPlannerRole"))
        cafe_sdk = cafe_rt.osdk(Actor(actor_id="human:retail_buyer", role="RetailBuyerRole"))

        # 1) 初始化持久化公共清算银行三企账户（M0 = 500 + 1000 + 2000 = 3500.00 元）
        bank_sdk.services.invoke(
            BankTreasuryService, "open_member_account",
            account_id=FARM_BANK_ACCOUNT, holder_name="云南生豆庄园", initial_deposit=Decimal("500.00"),
        )
        bank_sdk.services.invoke(
            BankTreasuryService, "open_member_account",
            account_id=ROASTERY_BANK_ACCOUNT, holder_name="精品烘焙工厂", initial_deposit=Decimal("1000.00"),
        )
        bank_sdk.services.invoke(
            BankTreasuryService, "open_member_account",
            account_id=RETAILER_BANK_ACCOUNT, holder_name="巷口咖啡馆", initial_deposit=Decimal("2000.00"),
        )

        # 2) 初始化三企物料与库存（上游 50kg 生豆；中游 0/0；下游 0）
        farm_sdk.services.invoke(
            FarmOperationsService, "register_harvest_lot",
            sku_code=SKU_GREEN, bean_name="云南保山一级水洗生豆",
            unit_price_per_kg=Decimal("40.00"), harvest_kg=Decimal("50.00"),
        )
        roast_sdk.services.invoke(
            RoasteryOpsService, "setup_sku_stock",
            sku_code=SKU_GREEN, item_name="云南保山一级水洗生豆",
            item_kind="RAW_GREEN", unit_price_per_kg=Decimal("40.00"), opening_kg=Decimal("0.00"),
        )
        roast_sdk.services.invoke(
            RoasteryOpsService, "setup_sku_stock",
            sku_code=SKU_ROASTED, item_name="云南水洗精品手冲熟豆",
            item_kind="ROASTED", unit_price_per_kg=Decimal("88.00"), opening_kg=Decimal("0.00"),
        )
        cafe_sdk.services.invoke(
            RetailerSupplyService, "register_bean_sku",
            sku_code=SKU_ROASTED, bean_name="云南水洗精品手冲熟豆",
            safety_stock_kg=Decimal("5.00"), opening_kg=Decimal("0.00"),
        )

        # L0 物理守恒期初快照
        init_physics = [
            NodePhysicsSnapshot(
                org_id="sc_clearing_bank",
                cash_positions=(
                    CashPosition(org_id="sc_bean_farm", currency="CNY", balance=Decimal("500.00")),
                    CashPosition(org_id="sc_coffee_roastery", currency="CNY", balance=Decimal("1000.00")),
                    CashPosition(org_id="sc_coffee_retailer", currency="CNY", balance=Decimal("2000.00")),
                ),
            ),
            NodePhysicsSnapshot(
                org_id="sc_bean_farm",
                custody_records=(CustodyRecord(asset_ref=SKU_GREEN, custodian_org="sc_bean_farm", quantity=Decimal("50.00"), unit="kg"),),
            ),
        ]

        # 3) 下游门店向中游烘焙厂发出标准熟豆采购单（10 kg × 88 = 880.00 元）
        roast_cat = cafe_sdk.call_readonly_service(
            cafe_rt.ontology.service_interfaces["SupplierTradeContract"].cls,
            "query_public_catalog",
            sku_code=SKU_ROASTED,
        )
        assert len(roast_cat) == 1
        roasted_price = Decimal(roast_cat[0]["标准单价（元/公斤）"])
        retail_po_amt = (demand_roasted_kg * roasted_price).quantize(Decimal("0.01"))
        esc_retail = bank_sdk.services.invoke(
            BankTreasuryService, "lock_escrow",
            payer_account_id=RETAILER_BANK_ACCOUNT,
            payee_account_id=ROASTERY_BANK_ACCOUNT,
            amount=retail_po_amt,
            reference_no="CAFE-RESTOCK-001",
        ).return_value["托管凭证号"]
        cpo_id = cafe_sdk.services.invoke(
            RetailerSupplyService, "place_restock_order",
            sku_code=SKU_ROASTED, quantity_kg=demand_roasted_kg,
            unit_price_per_kg=roasted_price, escrow_code=esc_retail,
        ).return_value["门店采购单号"]

        # 4) 中游以销定产 -> 按 1.25 BOM 向上游庄园采购生豆（12.50 kg × 40 = 500.00 元）
        rso_rows = roast_sdk.objects(RoasterySalesOrder).where(buyer_po_id=cpo_id).limit(5).all()
        assert len(rso_rows) == 1 and rso_rows[0].status == "CONFIRMED"
        rso_id = rso_rows[0].so_id

        needed_green_kg = (demand_roasted_kg * ROAST_INPUT_RATIO).quantize(Decimal("0.01"))
        farm_cat = roast_sdk.call_readonly_service(
            roast_rt.ontology.service_interfaces["SupplierTradeContract"].cls,
            "query_public_catalog",
            sku_code=SKU_GREEN,
        )
        assert len(farm_cat) == 1
        green_price = Decimal(farm_cat[0]["标准单价（元/公斤）"])
        green_po_amt = (needed_green_kg * green_price).quantize(Decimal("0.01"))
        esc_green = bank_sdk.services.invoke(
            BankTreasuryService, "lock_escrow",
            payer_account_id=ROASTERY_BANK_ACCOUNT,
            payee_account_id=FARM_BANK_ACCOUNT,
            amount=green_po_amt,
            reference_no="ROAST-GREEN-001",
        ).return_value["托管凭证号"]
        rpo_id = roast_sdk.services.invoke(
            RoasteryOpsService, "order_green_beans_from_farm",
            sku_code=SKU_GREEN, quantity_kg=needed_green_kg,
            unit_price_per_kg=green_price, escrow_code=esc_green,
        ).return_value["生豆采购单号"]

        # 5) 庄园发运 -> 烘焙厂验收放款 ¥500.00 -> BOM 烘焙 -> 发运门店 -> 门店验收放款 ¥880.00 -> 出杯 50 杯
        fso_rows = farm_sdk.objects(FarmSalesOrder).where(buyer_po_id=rpo_id).limit(5).all()
        assert len(fso_rows) == 1 and fso_rows[0].status == "CONFIRMED"
        fso_id = fso_rows[0].so_id
        farm_sdk.services.invoke(FarmOperationsService, "dispatch_sales_order", so_id=fso_id)

        rpo_in_transit = roast_sdk.objects(GreenPurchaseOrder).get(rpo_id)
        assert rpo_in_transit is not None and rpo_in_transit.status == "IN_TRANSIT"
        roast_sdk.services.invoke(RoasteryOpsService, "receive_green_bean_shipment", po_id=rpo_id)

        batch_res = roast_sdk.services.invoke(
            RoasteryOpsService, "execute_roast_batch",
            raw_sku_code=SKU_GREEN, finished_sku_code=SKU_ROASTED,
            target_roasted_kg=demand_roasted_kg,
        ).return_value
        roast_sdk.services.invoke(RoasteryOpsService, "ship_roasted_to_retailer", so_id=rso_id)

        cpo_in_transit = cafe_sdk.objects(RoastedPurchaseOrder).get(cpo_id)
        assert cpo_in_transit is not None and cpo_in_transit.status == "IN_TRANSIT"
        cafe_sdk.services.invoke(RetailerSupplyService, "receive_roasted_shipment", po_id=cpo_id)
        cafe_sdk.services.invoke(
            RetailerSupplyService, "brew_and_sell_cups",
            sku_code=SKU_ROASTED, customer_name="咖啡爱好者", cups=cups_to_brew, price_per_cup=Decimal("38.00"),
        )

        # 6) 同步在中国最小社会申报缴纳 13% 增值税（毛利 380.00 × 13% = 49.40 元）并做 cn_minimal_society 资金守恒检查
        vat_receipt: dict[str, Any] = {}
        cn_soc_physics_ok = True
        if settle_cn_vat:
            vat_base = (retail_po_amt - green_po_amt).quantize(Decimal("0.01"))
            vat_amt = (vat_base * Decimal("0.13")).quantize(Decimal("0.01"))
            vat_receipt = cn_soc.file_and_settle_cn_vat(
                taxpayer_org="sc_coffee_roastery",
                remittance_ref=f"VAT-ROAST-{rso_id}",
                period="2026-Q4",
                taxable_base=vat_base,
                vat_rate=Decimal("0.13"),
                tax_amount=vat_amt,
            )
            cn_soc_rep = cn_soc.verify_physics()
            cn_soc_physics_ok = cn_soc_rep.ok

        elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)

        # 7) L0 三条物理守恒律权威审计（check_federation_physics）
        farm_lot = farm_sdk.objects(GreenBeanLot).get(SKU_GREEN)
        roast_raw = roast_sdk.objects(RoasteryStock).get(SKU_GREEN)
        roast_fin = roast_sdk.objects(RoasteryStock).get(SKU_ROASTED)
        roast_batches = roast_sdk.objects(RoastBatchOrder).limit(10).all()
        retail_st = cafe_sdk.objects(RetailBeanStock).get(SKU_ROASTED)
        assert farm_lot and roast_raw and roast_fin and retail_st

        total_roast_loss = sum((b.roast_loss_kg for b in roast_batches), Decimal("0.00"))
        end_mass = (
            farm_lot.on_hand_kg
            + farm_lot.in_transit_kg
            + roast_raw.on_hand_kg
            + roast_fin.on_hand_kg
            + roast_fin.in_transit_out_kg
            + total_roast_loss
            + retail_st.on_hand_kg
            + retail_st.brewed_consumed_kg
        )
        mass_drift = (end_mass - farm_lot.harvested_kg).quantize(Decimal("0.01"))

        acct_farm = bank_sdk.objects(BankAccount).get(FARM_BANK_ACCOUNT)
        acct_roast = bank_sdk.objects(BankAccount).get(ROASTERY_BANK_ACCOUNT)
        acct_cafe = bank_sdk.objects(BankAccount).get(RETAILER_BANK_ACCOUNT)
        assert acct_farm and acct_roast and acct_cafe
        bank_drift = bank_sdk.services.invoke(BankTreasuryService, "kpi_conservation_drift")
        in_escrow = bank_sdk.services.invoke(BankTreasuryService, "kpi_in_escrow_amount")
        total_cleared = bank_sdk.services.invoke(BankTreasuryService, "kpi_total_cleared_volume")

        final_physics = [
            NodePhysicsSnapshot(
                org_id="sc_clearing_bank",
                cash_positions=(
                    CashPosition(org_id="sc_bean_farm", currency="CNY", balance=acct_farm.available_balance),
                    CashPosition(org_id="sc_coffee_roastery", currency="CNY", balance=acct_roast.available_balance),
                    CashPosition(org_id="sc_coffee_retailer", currency="CNY", balance=acct_cafe.available_balance),
                ),
            ),
            NodePhysicsSnapshot(
                org_id="sc_bean_farm",
                custody_records=(CustodyRecord(asset_ref=SKU_GREEN, custodian_org="sc_bean_farm", quantity=farm_lot.on_hand_kg, unit="kg"),),
                commitments=(
                    BilateralCommitmentView(
                        commitment_id=rpo_id, observer_org="sc_bean_farm",
                        issuer_org="sc_coffee_roastery", counterparty_org="sc_bean_farm",
                        amount=Money(amount=green_po_amt, currency="CNY"), state="SETTLED",
                    ),
                ),
            ),
            NodePhysicsSnapshot(
                org_id="sc_coffee_roastery",
                custody_records=(
                    CustodyRecord(asset_ref=SKU_GREEN, custodian_org="sc_coffee_roastery", quantity=roast_raw.on_hand_kg, unit="kg"),
                    CustodyRecord(asset_ref=SKU_ROASTED, custodian_org="sc_coffee_roastery", quantity=roast_fin.on_hand_kg, unit="kg"),
                ),
                transformation_certificates=(
                    PhysicalTransformationCertificate(
                        cert_id=batch_res["烘焙工单号"],
                        attested_by_org="sc_coffee_roastery",
                        kind="production",
                        inputs=(AssetQuantityTerm(asset_ref=SKU_GREEN, quantity=needed_green_kg, unit="kg"),),
                        outputs=(AssetQuantityTerm(asset_ref=SKU_ROASTED, quantity=demand_roasted_kg, unit="kg"),),
                        reason="1.25:1 精品咖啡烘焙 BOM 转化（20% 失水损耗）",
                    ),
                ),
                commitments=(
                    BilateralCommitmentView(
                        commitment_id=rpo_id, observer_org="sc_coffee_roastery",
                        issuer_org="sc_coffee_roastery", counterparty_org="sc_bean_farm",
                        amount=Money(amount=green_po_amt, currency="CNY"), state="SETTLED",
                    ),
                    BilateralCommitmentView(
                        commitment_id=cpo_id, observer_org="sc_coffee_roastery",
                        issuer_org="sc_coffee_retailer", counterparty_org="sc_coffee_roastery",
                        amount=Money(amount=retail_po_amt, currency="CNY"), state="SETTLED",
                    ),
                ),
            ),
            NodePhysicsSnapshot(
                org_id="sc_coffee_retailer",
                custody_records=(CustodyRecord(asset_ref=SKU_ROASTED, custodian_org="sc_coffee_retailer", quantity=retail_st.on_hand_kg, unit="kg"),),
                loss_certificates=(
                    PhysicalLossCertificate(
                        asset_ref=SKU_ROASTED,
                        quantity=retail_st.brewed_consumed_kg,
                        unit="kg",
                        attested_by_org="sc_coffee_retailer",
                        reason=f"门店出杯消费 {cups_to_brew} 杯",
                    ),
                ),
                commitments=(
                    BilateralCommitmentView(
                        commitment_id=cpo_id, observer_org="sc_coffee_retailer",
                        issuer_org="sc_coffee_retailer", counterparty_org="sc_coffee_roastery",
                        amount=Money(amount=retail_po_amt, currency="CNY"), state="SETTLED",
                    ),
                ),
            ),
        ]
        l0_report = check_federation_physics(init_physics, final_physics, require_epoch_closure=True)
        relay_summary = SQLiteFederationRelay(relay_path).summarize_messages(limit=30)

        return {
            "protocol": "step1_standard_rea_and_cn_minimal_society",
            "elapsed_ms": elapsed_ms,
            "llm_calls": 0,
            "uscc_attestation": {
                "farm_uscc": USCC_FARM,
                "roastery_uscc": USCC_ROASTERY,
                "retailer_uscc": USCC_RETAILER,
                "all_active": bool(att_roast["active"] and att_farm["active"]),
            },
            "orders": {"retail_po": cpo_id, "roastery_so": rso_id, "roastery_po": rpo_id, "farm_so": fso_id},
            "roast_batch": batch_res,
            "cn_vat_settled": bool(vat_receipt),
            "cn_society_cash_conservation_ok": cn_soc_physics_ok,
            "l0_physics": {
                "ok": l0_report.ok,
                "violations": [v.model_dump(mode="json") for v in l0_report.violations],
                "total_conservation_loss": f"{l0_report.total_conservation_loss:.2f}",
            },
            "mass_conservation": {
                "harvested_kg": f"{farm_lot.harvested_kg:.2f}",
                "farm_on_hand_kg": f"{farm_lot.on_hand_kg:.2f}",
                "roast_loss_kg": f"{total_roast_loss:.2f}",
                "retail_on_hand_kg": f"{retail_st.on_hand_kg:.2f}",
                "retail_brewed_kg": f"{retail_st.brewed_consumed_kg:.2f}",
                "mass_drift_kg": f"{mass_drift:.2f}",
            },
            "monetary_conservation": {
                "farm_balance": f"{acct_farm.available_balance:.2f}",
                "roastery_balance": f"{acct_roast.available_balance:.2f}",
                "retailer_balance": f"{acct_cafe.available_balance:.2f}",
                "in_escrow": f"{in_escrow:.2f}",
                "total_cleared": f"{total_cleared:.2f}",
                "bank_drift": f"{bank_drift:.2f}",
            },
            "relay_clearing_summary": relay_summary["summary"],
        }
    finally:
        cn_soc.close()
        cafe_rt.close()
        roast_rt.close()
        farm_rt.close()
        bank_rt.close()
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


__all__ = [
    "SKU_GREEN",
    "SKU_ROASTED",
    "USCC_FARM",
    "USCC_ROASTERY",
    "USCC_RETAILER",
    "run_step1_standard_supply_chain",
]
