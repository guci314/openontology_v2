"""第一步：基于标准本体论契约的精品咖啡三段供应链自动化回归与对抗测试。"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from openontology import Actor, InvariantError
from openontology.distill.compiler import evaluate_pim_gates
from openontology.mcp.fde_tools import verify_wiring

from examples.coffee_supply_chain.domain.bank_domain import BankAccount, BankTreasuryService, EscrowVoucher
from examples.coffee_supply_chain.runtime.bank_runtime import build_runtime as build_bank_runtime
from examples.coffee_supply_chain.domain.farm_domain import FarmOperationsService, GreenBeanLot
from examples.coffee_supply_chain.runtime.farm_runtime import FARM_BANK_ACCOUNT, build_runtime as build_farm_runtime
from examples.coffee_supply_chain.domain.retailer_domain import RetailerSupplyService, RoastedPurchaseOrder
from examples.coffee_supply_chain.runtime.retailer_runtime import RETAILER_BANK_ACCOUNT, build_runtime as build_retailer_runtime
from examples.coffee_supply_chain.domain.roastery_domain import (
    GreenPurchaseOrder,
    RoasteryOpsService,
    RoasterySalesOrder,
)
from examples.coffee_supply_chain.runtime.roastery_runtime import ROASTERY_BANK_ACCOUNT, build_runtime as build_roastery_runtime
from examples.coffee_supply_chain.runtime.step1_runner import SKU_GREEN, SKU_ROASTED, run_step1_standard_supply_chain


def test_step1_all_four_worlds_pass_strict_pim_gates_and_wiring() -> None:
    root = Path(__file__).resolve().parents[1]
    for dom_name, rt_name in (
        ("bank_domain.py", "bank_runtime.py"),
        ("farm_domain.py", "farm_runtime.py"),
        ("roastery_domain.py", "roastery_runtime.py"),
        ("retailer_domain.py", "retailer_runtime.py"),
    ):
        snap = evaluate_pim_gates(root / "domain" / dom_name, strict_warnings=True, run_falsifier=True)
        assert snap.passed, f"{dom_name} failed PIM gates: {snap.pim_violations}"
        assert snap.pim_violations == []
        assert snap.pim_warnings == []
        assert snap.adversarial_escapes == 0

        w = verify_wiring(str(root / "runtime" / rt_name))
        assert w["ok"] is True, (rt_name, w)
        assert not w.get("unbound_targets"), (rt_name, w)


def test_step1_cascading_three_tier_loop_mass_and_monetary_conservation(tmp_path: Path) -> None:
    res = run_step1_standard_supply_chain(db_dir=tmp_path)
    assert res["llm_calls"] == 0
    assert res["uscc_attestation"]["all_active"] is True
    assert res["cn_vat_settled"] is True
    assert res["cn_society_cash_conservation_ok"] is True
    assert res["l0_physics"]["ok"] is True, res["l0_physics"]
    assert res["l0_physics"]["total_conservation_loss"] == "0.00"
    # 物理质量守恒：50.00 kg 采收 = 37.50 kg 庄园在库 + 2.50 kg 烘损 + 9.00 kg 门店在库 + 1.00 kg 出杯消耗
    mc = res["mass_conservation"]
    assert mc["harvested_kg"] == "50.00"
    assert mc["farm_on_hand_kg"] == "37.50"
    assert mc["roast_loss_kg"] == "2.50"
    assert mc["retail_on_hand_kg"] == "9.00"
    assert mc["retail_brewed_kg"] == "1.00"
    assert mc["mass_drift_kg"] == "0.00"

    # 四式货币守恒：500+1000+2000=3500 -> 1000 + 1380 + 1120 = 3500，在途托管归零，总清分 1380.00
    fc = res["monetary_conservation"]
    assert fc["farm_balance"] == "1000.00"
    assert fc["roastery_balance"] == "1380.00"
    assert fc["retailer_balance"] == "1120.00"
    assert fc["in_escrow"] == "0.00"
    assert fc["total_cleared"] == "1380.00"
    assert fc["bank_drift"] == "0.00"

    # 共享中继宏观清分总额与银行精确一致（1380.00 元，零在途）
    rs = res["relay_clearing_summary"]
    assert rs["settled_clearing_volume"] == "1380.00"
    assert rs["in_transit_count"] == 0


def test_step1_adversarial_guards_forged_escrow_out_of_stock_refund_and_schema_rigidity(tmp_path: Path) -> None:
    """验证第一步标准契约的刚性安全红线与固定 Schema 刚性边界（为第二步零知识对照提供基线）：
    1. 伪造托管码 / 收款方错配托管码 -> 明确拒单，零货零款变动；
    2. 庄园缺货超买（999 kg > 20 kg）-> 庄园拒单并自动触发银行全额解冻退回烘焙厂资金；
    3. 烘焙厂无熟豆现货强行发运 -> 内核红线拦截 INSUFFICIENT_ROASTED_STOCK；
    4. 异构编码不对齐（门店发 'YN-BAG-5KG' 而非 'ROAST-YN-WASH'）-> 立即硬拒单（揭示第一步的刚性边界）。
    """
    relay_path = tmp_path / "adv_relay.sqlite3"
    bank_rt = build_bank_runtime(db_url=f"sqlite:///{tmp_path / 'bank.sqlite3'}", relay_db_path=relay_path)
    farm_rt = build_farm_runtime(db_url=f"sqlite:///{tmp_path / 'farm.sqlite3'}", relay_db_path=relay_path)
    roast_rt = build_roastery_runtime(db_url=f"sqlite:///{tmp_path / 'roastery.sqlite3'}", relay_db_path=relay_path)
    cafe_rt = build_retailer_runtime(db_url=f"sqlite:///{tmp_path / 'retailer.sqlite3'}", relay_db_path=relay_path)

    try:
        bank_sdk = bank_rt.osdk(Actor(actor_id="human:clearing_officer", role="ClearingOfficerRole"))
        farm_sdk = farm_rt.osdk(Actor(actor_id="human:farm_manager", role="FarmManagerRole"))
        roast_sdk = roast_rt.osdk(Actor(actor_id="human:roastery_planner", role="RoasteryPlannerRole"))
        cafe_sdk = cafe_rt.osdk(Actor(actor_id="human:retail_buyer", role="RetailBuyerRole"))

        bank_sdk.services.invoke(
            BankTreasuryService, "open_member_account",
            account_id=FARM_BANK_ACCOUNT, holder_name="云南生豆庄园", initial_deposit=Decimal("100.00"),
        )
        bank_sdk.services.invoke(
            BankTreasuryService, "open_member_account",
            account_id=ROASTERY_BANK_ACCOUNT, holder_name="精品烘焙工厂", initial_deposit=Decimal("5000.00"),
        )
        bank_sdk.services.invoke(
            BankTreasuryService, "open_member_account",
            account_id=RETAILER_BANK_ACCOUNT, holder_name="巷口咖啡馆", initial_deposit=Decimal("3000.00"),
        )

        farm_sdk.services.invoke(
            FarmOperationsService, "register_harvest_lot",
            sku_code=SKU_GREEN, bean_name="云南保山生豆", unit_price_per_kg=Decimal("40.00"), harvest_kg=Decimal("20.00"),
        )
        roast_sdk.services.invoke(
            RoasteryOpsService, "setup_sku_stock",
            sku_code=SKU_GREEN, item_name="云南保山生豆", item_kind="RAW_GREEN", unit_price_per_kg=Decimal("40.00"),
        )
        roast_sdk.services.invoke(
            RoasteryOpsService, "setup_sku_stock",
            sku_code=SKU_ROASTED, item_name="云南水洗熟豆", item_kind="ROASTED", unit_price_per_kg=Decimal("88.00"),
        )
        cafe_sdk.services.invoke(
            RetailerSupplyService, "register_bean_sku", sku_code=SKU_ROASTED, bean_name="云南水洗熟豆",
        )
        # 故意登记一个非标准异构编码用于测试第一步 Schema 刚性边界
        cafe_sdk.services.invoke(
            RetailerSupplyService, "register_bean_sku", sku_code="YN-BAG-5KG", bean_name="特级云南袋装豆",
        )

        # 1) 伪造托管码 -> 庄园明确拒单，零货零款损失
        fake_po_id = roast_sdk.services.invoke(
            RoasteryOpsService, "order_green_beans_from_farm",
            sku_code=SKU_GREEN, quantity_kg=Decimal("5.00"), unit_price_per_kg=Decimal("40.00"),
            escrow_code="ESC-FORGED-999",
        ).return_value["生豆采购单号"]
        assert roast_sdk.objects(GreenPurchaseOrder).get(fake_po_id).status == "REJECTED"
        assert farm_sdk.objects(GreenBeanLot).get(SKU_GREEN).on_hand_kg == Decimal("20.00")

        # 2) 超出庄园库存（100 kg × 40 = 4000 元，而庄园仅 20 kg）-> 拒单并自动解冻全额退回烘焙厂资金
        esc_over = bank_sdk.services.invoke(
            BankTreasuryService, "lock_escrow",
            payer_account_id=ROASTERY_BANK_ACCOUNT, payee_account_id=FARM_BANK_ACCOUNT,
            amount=Decimal("4000.00"), reference_no="OVERBUY-001",
        ).return_value["托管凭证号"]
        assert bank_sdk.objects(BankAccount).get(ROASTERY_BANK_ACCOUNT).available_balance == Decimal("1000.00")
        over_po_id = roast_sdk.services.invoke(
            RoasteryOpsService, "order_green_beans_from_farm",
            sku_code=SKU_GREEN, quantity_kg=Decimal("100.00"), unit_price_per_kg=Decimal("40.00"),
            escrow_code=esc_over,
        ).return_value["生豆采购单号"]
        assert roast_sdk.objects(GreenPurchaseOrder).get(over_po_id).status == "REJECTED"
        assert bank_sdk.objects(EscrowVoucher).get(esc_over).status == "REFUNDED"
        assert bank_sdk.objects(BankAccount).get(ROASTERY_BANK_ACCOUNT).available_balance == Decimal("5000.00")
        assert bank_sdk.services.invoke(BankTreasuryService, "kpi_conservation_drift") == Decimal("0.00")

        # 3) 烘焙厂接单但未采购烘焙强行发运 -> 拦截 INSUFFICIENT_ROASTED_STOCK
        esc_ok = bank_sdk.services.invoke(
            BankTreasuryService, "lock_escrow",
            payer_account_id=RETAILER_BANK_ACCOUNT, payee_account_id=ROASTERY_BANK_ACCOUNT,
            amount=Decimal("880.00"), reference_no="NOSHIP-001",
        ).return_value["托管凭证号"]
        cpo_ok = cafe_sdk.services.invoke(
            RetailerSupplyService, "place_restock_order",
            sku_code=SKU_ROASTED, quantity_kg=Decimal("10.00"), unit_price_per_kg=Decimal("88.00"),
            escrow_code=esc_ok,
        ).return_value["门店采购单号"]
        rso = roast_sdk.objects(RoasterySalesOrder).where(buyer_po_id=cpo_ok).limit(1).all()[0]
        with pytest.raises(InvariantError) as exc_nostock:
            roast_sdk.services.invoke(RoasteryOpsService, "ship_roasted_to_retailer", so_id=rso.so_id)
        assert exc_nostock.value.code == "INSUFFICIENT_ROASTED_STOCK"

        # 4) 异构 SKU 编码不对齐（YN-BAG-5KG vs ROAST-YN-WASH）-> 第一步硬拒单并退资（对比第二步零知识自然语言换算！）
        esc_het = bank_sdk.services.invoke(
            BankTreasuryService, "lock_escrow",
            payer_account_id=RETAILER_BANK_ACCOUNT, payee_account_id=ROASTERY_BANK_ACCOUNT,
            amount=Decimal("440.00"), reference_no="HET-SKU-001",
        ).return_value["托管凭证号"]
        het_po_id = cafe_sdk.services.invoke(
            RetailerSupplyService, "place_restock_order",
            sku_code="YN-BAG-5KG", quantity_kg=Decimal("5.00"), unit_price_per_kg=Decimal("88.00"),
            escrow_code=esc_het,
        ).return_value["门店采购单号"]
        het_po = cafe_sdk.objects(RoastedPurchaseOrder).get(het_po_id)
        assert het_po is not None and het_po.status == "REJECTED"
        assert "无此熟豆编码" in het_po.reject_reason
        assert bank_sdk.objects(EscrowVoucher).get(esc_het).status == "REFUNDED"
        assert bank_sdk.services.invoke(BankTreasuryService, "kpi_conservation_drift") == Decimal("0.00")
    finally:
        cafe_rt.close()
        roast_rt.close()
        farm_rt.close()
        bank_rt.close()
