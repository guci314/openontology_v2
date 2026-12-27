"""极简咖啡店 × 自然人跨世界上岗 Demo 回归测试。"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from openontology import Actor, IncentiveContract, InvariantError, PermissionDeniedError
from openontology.distill.compiler import evaluate_pim_gates
from openontology.mcp.fde_tools import verify_wiring
from openontology_stdlib.l1.natural_person import PersonBalanceSheet, PersonEmploymentLink
from openontology_stdlib.person_pool import PersonWorldPool

from examples.person_clockin_demo.domain import mini_cafe_domain as cafe_dom
from examples.person_clockin_demo.runtime import build_runtime, run_clockin_demo


def test_mini_cafe_passes_strict_pim_gates_and_wiring() -> None:
    root = Path(__file__).resolve().parents[1]
    snap = evaluate_pim_gates(root / "domain" / "mini_cafe_domain.py", strict_warnings=True, run_falsifier=True)
    assert snap.passed, f"PIM gates failed: violations={snap.pim_violations}, eav={snap.eav_violations}"
    assert snap.pim_violations == []
    assert snap.pim_warnings == []
    assert snap.adversarial_escapes == 0

    w = verify_wiring(str(root / "runtime" / "clockin_demo_runtime.py"))
    assert w["ok"] is True, w
    assert not w.get("unbound_targets")


def test_full_clockin_demo_end_to_end_conservation_and_revocation(tmp_path: Path) -> None:
    res = run_clockin_demo(use_live_llm=False, db_dir=tmp_path, verbose=False)
    assert len(res["served_orders"]) == 3
    assert res["zhang_ledger_entries"] >= 7
    # 120 base + 3 * 5 bonus = 135.00
    assert res["wage_paid"] == "135.00"
    # 1000 opening + (35 + 28 + 42 = 105) revenue - 135 wage = 970.00
    assert res["shop_final"]["累计营业收入（元）"] == "105.00"
    assert res["shop_final"]["累计已发工资（元）"] == "135.00"
    assert res["shop_final"]["当前现金余额（元）"] == "970.00"
    assert res["shop_final"]["累计出杯单数"] == 3
    # Zhang: 200 initial + 135 wage = 335.00 before consumption
    assert res["zhang_balance_after_wage"] == "335.00"
    assert Decimal(res["zhang_consumption_spend"]) > Decimal("0.00")
    assert Decimal(res["zhang_final_net_worth"]) == (
        Decimal("335.00") - Decimal(res["zhang_consumption_spend"])
    )
    assert res["employment_status_after_exit"] == "resigned"
    assert res["stale_handle_error_code"] == "ACTOR_DISABLED"
    assert (tmp_path / "mini_cafe.sqlite3").is_file()
    assert (tmp_path / "natural_persons.sqlite3").is_file()


def test_person_rls_isolation_cash_guard_and_kpi_layoff() -> None:
    cafe_rt = build_runtime()
    pool = PersonWorldPool()
    try:
        admin = cafe_rt.osdk(Actor(actor_id="system:owner", role="admin", unmasked=True))
        reg_id = admin.services.invoke(
            cafe_dom.CafeCounterService, "open_register", opening_cash=Decimal("50.00")
        ).return_value["收银台编号"]

        # 现金不足红线：收银台仅 50 元，发 100 元工资必须被拦截
        with pytest.raises(InvariantError) as exc_cash:
            admin.services.invoke(
                cafe_dom.CafeCounterService, "pay_barista_wage", register_id=reg_id, amount=Decimal("100.00")
            )
        assert exc_cash.value.code == "INSUFFICIENT_REGISTER_CASH"

        # 两人隐私隔离 + 连续 KPI 不达标自动裁员停岗
        pool.register_person(person_id="P-A", full_name="甲员工", initial_deposit=Decimal("100.00"))
        pool.register_person(person_id="P-B", full_name="乙员工", initial_deposit=Decimal("300.00"))
        assert pool.person_osdk("P-A").objects(PersonBalanceSheet).get("P-B") is None

        contract = IncentiveContract(
            contract_id="C-STRICT",
            employer_org="mini_cafe",
            role_name="BaristaRole",
            base_salary=Decimal("50.00"),
            kpi_bonus_rates={"orders_served": Decimal("5.00")},
            min_kpi_thresholds={"orders_served": Decimal("2")},
            consecutive_miss_limit=1,
        )
        ctx_a = pool.hire_person_into_enterprise(
            person_id="P-A",
            employer_org="mini_cafe",
            employer_rt=cafe_rt,
            role_name="BaristaRole",
            wage_rate=Decimal("10.00"),
            incentive_contract=contract,
        )
        # KPI=0 未达标且连续容忍上限=1 -> 自动裁员并吊销企业岗位句柄
        payout = pool.evaluate_manager_incentive(
            person_id="P-A",
            employer_org="mini_cafe",
            kpis={"orders_served": Decimal("0")},
            prior_consecutive_misses=0,
        )
        assert payout.should_terminate is True
        link_a = pool.person_osdk("P-A").objects(PersonEmploymentLink).get(ctx_a.employment_link_id)
        assert link_a is not None and link_a.status == "laid_off"
        with pytest.raises(PermissionDeniedError) as exc_fired:
            ctx_a.employer_osdk.services.invoke(
                cafe_dom.CafeCounterService,
                "place_order",
                register_id=reg_id,
                customer_name="已裁员测试",
                drink_name="美式",
                price=Decimal("20.00"),
            )
        assert exc_fired.value.code == "ACTOR_DISABLED"
    finally:
        pool.close()
        cafe_rt.close()


def test_menu_ordering_sold_out_and_served_order_refund_conservation() -> None:
    cafe_rt = build_runtime()
    try:
        barista = cafe_rt.osdk(Actor(actor_id="human:barista_default", role="BaristaRole"))
        open_res = barista.services.invoke(
            cafe_dom.CafeCounterService,
            "open_register",
            shop_name="巷口极简咖啡店",
            opening_cash=Decimal("100.00"),
        ).return_value
        reg_id = open_res["收银台编号"]
        assert open_res["常备饮品数"] == 5

        # 新增特色饮品并校验重名拦截
        added = barista.services.invoke(
            cafe_dom.CafeCounterService,
            "add_menu_item",
            drink_name="生椰拿铁",
            unit_price=Decimal("32.00"),
        ).return_value
        coconut_id = added["饮品编号"]
        with pytest.raises(InvariantError) as exc_dup:
            barista.services.invoke(
                cafe_dom.CafeCounterService,
                "add_menu_item",
                drink_name="生椰拿铁",
                unit_price=Decimal("30.00"),
            )
        assert exc_dup.value.code == "DUPLICATE_MENU_ITEM"

        # 直接点选菜单快速下单（不手打饮品名和单价，默认散客）
        ord1 = barista.services.invoke(
            cafe_dom.CafeCounterService,
            "place_order",
            register_id=reg_id,
            menu_item_id=coconut_id,
        ).return_value
        assert ord1["饮品名称"] == "生椰拿铁"
        assert ord1["金额（元）"] == "32.00"
        barista.services.invoke(cafe_dom.CafeCounterService, "brew_and_serve", order_id=ord1["订单编号"])

        # 售罄下架后不可再下单，恢复在售后可正常下单
        barista.services.invoke(
            cafe_dom.CafeCounterService,
            "set_menu_item_status",
            item_id=coconut_id,
            target_status="SOLD_OUT",
        )
        with pytest.raises(InvariantError) as exc_sold:
            barista.services.invoke(
                cafe_dom.CafeCounterService,
                "place_order",
                register_id=reg_id,
                menu_item_id=coconut_id,
            )
        assert exc_sold.value.code == "MENU_ITEM_SOLD_OUT"
        barista.services.invoke(
            cafe_dom.CafeCounterService,
            "set_menu_item_status",
            item_id=coconut_id,
            target_status="ON_SALE",
        )

        # 误点出杯后办理退单退款：现金、退单累计与有效出杯数同步冲红
        ref_res = barista.services.invoke(
            cafe_dom.CafeCounterService,
            "refund_order",
            order_id=ord1["订单编号"],
            reason="误点出杯冲红",
        ).return_value
        assert ref_res["订单状态"] == "已退单退款"
        assert ref_res["收银台余额（元）"] == "100.00"
        assert ref_res["累计出杯数"] == 0

        summary = barista.services.invoke(
            cafe_dom.CafeCounterService, "query_shop_summary", register_id=reg_id
        )
        assert summary["累计营业收入（元）"] == "32.00"
        assert summary["累计退单退款（元）"] == "32.00"
        assert summary["净营业收入（元）"] == "0.00"
        assert summary["当前现金余额（元）"] == "100.00"
        assert summary["累计出杯单数"] == 0

        # 边缘场景 1：点选菜单饮品的同时自定义折后价与备注名（如会员价）应准确按实收价记账
        ord_custom = barista.services.invoke(
            cafe_dom.CafeCounterService,
            "place_order",
            register_id=reg_id,
            customer_name="会员周女士",
            menu_item_id=coconut_id,
            drink_name="生椰拿铁（少冰会员价）",
            price=Decimal("28.00"),
        ).return_value
        assert ord_custom["饮品名称"] == "生椰拿铁（少冰会员价）"
        assert ord_custom["金额（元）"] == "28.00"

        # 边缘场景 2：已接单待制作后，即便该饮品临时被标记售罄下架，已接订单仍可顺利出杯收银
        barista.services.invoke(
            cafe_dom.CafeCounterService,
            "set_menu_item_status",
            item_id=coconut_id,
            target_status="SOLD_OUT",
        )
        served_custom = barista.services.invoke(
            cafe_dom.CafeCounterService, "brew_and_serve", order_id=ord_custom["订单编号"]
        ).return_value
        assert served_custom["收银台余额（元）"] == "128.00"
        assert served_custom["累计出杯数"] == 1
        barista.services.invoke(
            cafe_dom.CafeCounterService,
            "set_menu_item_status",
            item_id=coconut_id,
            target_status="ON_SALE",
        )

        # 重复退单必须拦截
        with pytest.raises(InvariantError) as exc_ref2:
            barista.services.invoke(
                cafe_dom.CafeCounterService,
                "refund_order",
                order_id=ord1["订单编号"],
                reason="重复退单测试",
            )
        assert exc_ref2.value.code == "ORDER_NOT_REFUNDABLE"

        # 现金不足以退款时必须拦截，守住非负现金红线
        ord2 = barista.services.invoke(
            cafe_dom.CafeCounterService,
            "place_order",
            register_id=reg_id,
            customer_name="陈先生",
            menu_item_id=coconut_id,
        ).return_value
        barista.services.invoke(cafe_dom.CafeCounterService, "brew_and_serve", order_id=ord2["订单编号"])
        # 当前余额 160.00（128 + 32），发掉 140.00 工资后仅余 20.00，不足退 32.00
        barista.services.invoke(
            cafe_dom.CafeCounterService, "pay_barista_wage", register_id=reg_id, amount=Decimal("140.00")
        )
        with pytest.raises(InvariantError) as exc_nocash:
            barista.services.invoke(
                cafe_dom.CafeCounterService,
                "refund_order",
                order_id=ord2["订单编号"],
                reason="现金不足退款测试",
            )
        assert exc_nocash.value.code == "INSUFFICIENT_REGISTER_CASH"
    finally:
        cafe_rt.close()
