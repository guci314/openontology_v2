"""极简咖啡店 × 自然人 RFC-0010 分形世界跨中继回归测试。"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from openontology import Actor, InvariantError, PermissionDeniedError
from openontology.distill.compiler import evaluate_pim_gates
from openontology.mcp.fde_tools import list_unbound_targets, verify_wiring
from openontology.runtime import SQLiteFederationRelay
from openontology_stdlib.l1.natural_person import NaturalPersonService, PersonEmploymentLink
from openontology_stdlib.natural_person_runtime import build_runtime as build_natural_person_runtime

from examples.person_clockin_demo.domain import mini_cafe_domain as cafe_dom
from examples.person_clockin_demo.runtime import build_runtime, run_clockin_demo


def test_mini_cafe_passes_strict_pim_gates_and_wiring() -> None:
    root = Path(__file__).resolve().parents[1]
    snap = evaluate_pim_gates(root / "domain" / "mini_cafe_domain.py", strict_warnings=True, run_falsifier=True)
    assert snap.passed, f"PIM gates failed: violations={snap.pim_violations}, eav={snap.eav_violations}"
    assert snap.pim_violations == []
    assert snap.pim_warnings == []
    assert snap.adversarial_escapes == 0

    rt_path = str(root / "runtime" / "clockin_demo_runtime.py")
    unbound = list_unbound_targets(rt_path)
    assert unbound["unbound_count"] == 0
    assert unbound["unbound"]["roles"] == []
    assert unbound["unbound"]["service_interfaces"] == []
    assert unbound["unbound"]["agent_interfaces"] == []

    w = verify_wiring(rt_path)
    assert w["ok"] is True, w
    assert not w.get("unbound_targets")
    assert set(w["bound_roles"]) == {"StoreManagerRole", "BaristaRole", "CustomerSelfServiceRole"}
    assert set(w["bound_services"]) == {"WorkerDirectoryInterface", "PayrollSettlementInterface"}
    assert w["public_services"] == ["CafePublicService"]
    assert w["public_roles"] == ["CustomerSelfServiceRole"]


def test_full_clockin_demo_end_to_end_conservation_and_revocation(tmp_path: Path) -> None:
    res = run_clockin_demo(db_dir=tmp_path, verbose=False)
    assert res["public_menu_count"] == 5
    assert res["public_directory_count"] >= 2
    assert set(res["blocked_manager_ops"]) == {
        "open_register",
        "add_menu_item",
        "dismiss_barista",
        "remit_shift_wage",
    }
    assert res["unclocked_brew_error_code"] == "SHIFT_CLOCK_IN_REQUIRED"
    assert len(res["served_orders"]) == 3
    assert res["zhang_ledger_entries"] >= 8
    # 8.00h * 25.00 + 3 cups * 5.00 = 215.00
    assert res["wage_paid"] == "215.00"
    assert res["remittance_status"] == "SETTLED"
    # 1000 opening + (22 + 28 + 35 = 85) revenue - 215 wage = 870.00
    assert res["shop_final"]["累计营业收入（元）"] == "85.00"
    assert res["shop_final"]["累计已发工资（元）"] == "215.00"
    assert res["shop_final"]["在途待清算工资（元）"] == "0.00"
    assert res["shop_final"]["当前现金余额（元）"] == "870.00"
    assert res["shop_final"]["累计出杯单数"] == 3
    # Zhang: 200 initial + 215 wage = 415.00
    assert res["zhang_balance_after_wage"] == "415.00"
    assert res["zhang_final_net_worth"] == "415.00"
    assert res["employment_status_after_exit"] == "resigned"
    assert res["stale_handle_error_code"] in {"ACTOR_DISABLED", "BINDING_REVOKED"}
    assert (tmp_path / "mini_cafe.sqlite3").is_file()
    assert (tmp_path / "natural_persons.sqlite3").is_file()
    assert (tmp_path / "relay.sqlite3").is_file()

    # Check both downward Service Slot bindings persisted on relay-backed runtime
    cafe_rt = build_runtime(
        db_url=f"sqlite:///{tmp_path / 'mini_cafe.sqlite3'}",
        relay_db_path=tmp_path / "relay.sqlite3",
    )
    try:
        svc_bindings = cafe_rt.world_bindings.list(slot_kind="service", include_revoked=False)
        bound_slots = {b.slot_name for b in svc_bindings}
        assert {"WorkerDirectoryInterface", "PayrollSettlementInterface"} <= bound_slots
    finally:
        cafe_rt.close()


def test_payroll_definite_reject_refund_and_pending_keeps_in_transit(tmp_path: Path) -> None:
    relay_path = tmp_path / "relay.sqlite3"
    cafe_rt = build_runtime(
        db_url=f"sqlite:///{tmp_path / 'cafe.sqlite3'}",
        relay_db_path=relay_path,
    )
    np_rt = None
    try:
        admin_cafe = cafe_rt.osdk(Actor(actor_id="system:test", role="admin", unmasked=True))
        manager = cafe_rt.osdk(Actor(actor_id="human:manager_default", role="StoreManagerRole"))

        reg_id = manager.services.invoke(
            cafe_dom.CafeCounterService, "open_register", opening_cash=Decimal("500.00")
        ).return_value["收银台编号"]

        # 1) 尚无自然人世界在线：发起聘任暂存 PENDING，手动激活为 ACTIVE；随后发薪保持 IN_TRANSIT 严禁自动退款
        offline_hire = manager.services.invoke(
            cafe_dom.CafeCounterService,
            "hire_federated_barista",
            person_id="P-OFFLINE",
            barista_name="离线员工",
            hourly_wage=Decimal("20.00"),
        ).return_value
        offline_asgn_id = offline_hire["聘任单编号"]
        assert admin_cafe.objects(cafe_dom.BaristaAssignment).get(offline_asgn_id).status == "PENDING"
        admin_cafe.services.invoke(
            cafe_dom.CafeCounterService,
            "activate_barista_assignment",
            assignment_id=offline_asgn_id,
        )
        rem_offline = manager.services.invoke(
            cafe_dom.CafeCounterService,
            "remit_barista_wage",
            register_id=reg_id,
            assignment_id=offline_asgn_id,
            amount=Decimal("60.00"),
        ).return_value
        rem_off_obj = admin_cafe.objects(cafe_dom.WageRemittance).get(rem_offline["发薪清算单号"])
        assert rem_off_obj is not None and rem_off_obj.status == "IN_TRANSIT"
        reg_mid = admin_cafe.objects(cafe_dom.CafeRegister).get(reg_id)
        assert reg_mid is not None
        assert reg_mid.cash_balance == Decimal("440.00")
        assert reg_mid.wages_in_transit == Decimal("60.00")

        # 2) 再建一名尚未在对端注册的 P-GHOST 聘任单并激活，随后上线自然人世界 -> 明确拒收退回现金
        ghost_hire = manager.services.invoke(
            cafe_dom.CafeCounterService,
            "hire_federated_barista",
            person_id="P-GHOST",
            barista_name="不存在账户",
            hourly_wage=Decimal("20.00"),
        ).return_value
        ghost_asgn_id = ghost_hire["聘任单编号"]
        admin_cafe.services.invoke(
            cafe_dom.CafeCounterService,
            "activate_barista_assignment",
            assignment_id=ghost_asgn_id,
        )

        # 启动自然人世界（此时 P-GHOST 不存在）
        np_rt = build_natural_person_runtime(
            db_url=f"sqlite:///{tmp_path / 'np.sqlite3'}",
            relay_db_path=relay_path,
        )
        rem_rej = manager.services.invoke(
            cafe_dom.CafeCounterService,
            "remit_barista_wage",
            register_id=reg_id,
            assignment_id=ghost_asgn_id,
            amount=Decimal("80.00"),
        ).return_value
        rem_rej_obj = admin_cafe.objects(cafe_dom.WageRemittance).get(rem_rej["发薪清算单号"])
        assert rem_rej_obj is not None and rem_rej_obj.status == "REJECTED_REFUNDED"
        reg_end = admin_cafe.objects(cafe_dom.CafeRegister).get(reg_id)
        assert reg_end is not None
        # 500 - 60 (仍在途) - 80 + 80 (拒收退回) = 440.00
        assert reg_end.cash_balance == Decimal("440.00")
        assert reg_end.wages_in_transit == Decimal("60.00")
        assert SQLiteFederationRelay(relay_path).list_worlds(ontology_name="mini_cafe")
    finally:
        if np_rt is not None:
            np_rt.close()
        cafe_rt.close()


def test_dismiss_barista_requires_clock_out_and_revokes_handle(tmp_path: Path) -> None:
    relay_path = tmp_path / "relay.sqlite3"
    np_rt = build_natural_person_runtime(
        db_url=f"sqlite:///{tmp_path / 'np.sqlite3'}",
        relay_db_path=relay_path,
    )
    cafe_rt = build_runtime(
        db_url=f"sqlite:///{tmp_path / 'cafe.sqlite3'}",
        relay_db_path=relay_path,
    )
    try:
        mgr = cafe_rt.osdk(Actor(actor_id="human:manager_default", role="StoreManagerRole"))
        steward = np_rt.osdk(Actor(actor_id="human:registry_steward", role="PersonRegistrySteward"))
        reg_id = mgr.services.invoke(
            cafe_dom.CafeCounterService, "open_register", opening_cash=Decimal("200.00")
        ).return_value["收银台编号"]
        steward.services.invoke(
            NaturalPersonService,
            "register_person",
            person_id="P-DIS",
            full_name="待解聘员工",
            initial_deposit=Decimal("50.00"),
        )
        asgn_id = mgr.services.invoke(
            cafe_dom.CafeCounterService,
            "hire_federated_barista",
            person_id="P-DIS",
            barista_name="待解聘员工",
            hourly_wage=Decimal("25.00"),
        ).return_value["聘任单编号"]
        barista_sdk = cafe_rt.osdk(Actor(actor_id="person:P-DIS", role="BaristaRole"))
        shift_id = barista_sdk.services.invoke(
            cafe_dom.CafeCounterService, "clock_in", register_id=reg_id
        ).return_value["考勤班次单号"]

        # 当班中直接解聘必须拦截
        with pytest.raises(InvariantError) as exc_active:
            mgr.services.invoke(
                cafe_dom.CafeCounterService,
                "dismiss_barista",
                assignment_id=asgn_id,
                reason="违规尝试当班解聘",
            )
        assert exc_active.value.code == "SHIFT_STILL_ACTIVE"

        # 完成下班打卡后可正常解聘并同步撤权
        barista_sdk.services.invoke(
            cafe_dom.CafeCounterService, "clock_out", shift_id=shift_id, clocked_in_hours=Decimal("4.00")
        )
        mgr.services.invoke(
            cafe_dom.CafeCounterService,
            "dismiss_barista",
            assignment_id=asgn_id,
            reason="合同到期解绑",
        )
        with pytest.raises(PermissionDeniedError) as exc_rev:
            barista_sdk.services.invoke(
                cafe_dom.CafeCounterService,
                "place_order",
                register_id=reg_id,
                customer_name="解聘后测试",
                drink_name="冰美式",
                price=Decimal("22.00"),
            )
        assert exc_rev.value.code in {"ACTOR_DISABLED", "BINDING_REVOKED"}

        # 自然人侧聘任关系同步转为终态
        np_admin = np_rt.osdk(Actor(actor_id="system:check", role="admin", unmasked=True))
        links = np_admin.objects(PersonEmploymentLink).where(person_id="P-DIS").limit(10).all()
        assert links and all(lk.status == "terminated" for lk in links)
    finally:
        np_rt.close()
        cafe_rt.close()


def test_menu_ordering_sold_out_and_served_order_refund_conservation() -> None:
    cafe_rt = build_runtime()
    try:
        manager = cafe_rt.osdk(Actor(actor_id="human:manager_default", role="StoreManagerRole"))
        default_barista = cafe_rt.osdk(Actor(actor_id="human:barista_default", role="BaristaRole"))
        open_res = manager.services.invoke(
            cafe_dom.CafeCounterService,
            "open_register",
            shop_name="巷口极简咖啡店",
            opening_cash=Decimal("100.00"),
        ).return_value
        reg_id = open_res["收银台编号"]
        assert open_res["常备饮品数"] == 5

        # 新增特色饮品并校验重名拦截（店长动作）
        added = manager.services.invoke(
            cafe_dom.CafeCounterService,
            "add_menu_item",
            drink_name="生椰拿铁",
            unit_price=Decimal("32.00"),
        ).return_value
        coconut_id = added["饮品编号"]
        with pytest.raises(InvariantError) as exc_dup:
            manager.services.invoke(
                cafe_dom.CafeCounterService,
                "add_menu_item",
                drink_name="生椰拿铁",
                unit_price=Decimal("30.00"),
            )
        assert exc_dup.value.code == "DUPLICATE_MENU_ITEM"

        # 未绑定在岗雇员/未打卡的默认账号严禁绕过打卡直接接单或出杯
        with pytest.raises(InvariantError) as exc_default_unclocked:
            default_barista.services.invoke(
                cafe_dom.CafeCounterService,
                "place_order",
                register_id=reg_id,
                menu_item_id=coconut_id,
            )
        assert exc_default_unclocked.value.code == "SHIFT_CLOCK_IN_REQUIRED"

        # 聘任并在岗打卡后执业
        manager.services.invoke(
            cafe_dom.CafeCounterService,
            "hire_federated_barista",
            person_id="P-MENU",
            barista_name="测试咖啡师",
            hourly_wage=Decimal("25.00"),
        )
        barista = cafe_rt.osdk(Actor(actor_id="person:P-MENU", role="BaristaRole"))
        barista.services.invoke(cafe_dom.CafeCounterService, "clock_in", register_id=reg_id)

        # 咖啡师直接点选菜单快速下单
        ord1 = barista.services.invoke(
            cafe_dom.CafeCounterService,
            "place_order",
            register_id=reg_id,
            menu_item_id=coconut_id,
        ).return_value
        assert ord1["饮品名称"] == "生椰拿铁"
        assert ord1["金额（元）"] == "32.00"

        # 默认无班次咖啡师账号试图代为出杯必须被拦截（P0 红线回归）
        with pytest.raises(InvariantError) as exc_default_brew:
            default_barista.services.invoke(
                cafe_dom.CafeCounterService,
                "brew_and_serve",
                order_id=ord1["订单编号"],
            )
        assert exc_default_brew.value.code == "SHIFT_CLOCK_IN_REQUIRED"

        barista.services.invoke(cafe_dom.CafeCounterService, "brew_and_serve", order_id=ord1["订单编号"])

        # 售罄下架后不可再下单，恢复在售后可正常下单
        manager.services.invoke(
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
        manager.services.invoke(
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

        summary = manager.services.invoke(
            cafe_dom.CafeCounterService, "query_shop_summary", register_id=reg_id
        )
        assert summary["累计营业收入（元）"] == "32.00"
        assert summary["累计退单退款（元）"] == "32.00"
        assert summary["净营业收入（元）"] == "0.00"
        assert summary["当前现金余额（元）"] == "100.00"
        assert summary["累计出杯单数"] == 0

        # 重复退单必须拦截
        with pytest.raises(InvariantError) as exc_ref2:
            barista.services.invoke(
                cafe_dom.CafeCounterService,
                "refund_order",
                order_id=ord1["订单编号"],
                reason="重复退单测试",
            )
        assert exc_ref2.value.code == "ORDER_NOT_REFUNDABLE"

        # 咖啡师不能查看店长经营汇总
        with pytest.raises(PermissionDeniedError):
            barista.services.invoke(cafe_dom.CafeCounterService, "query_shop_summary", register_id=reg_id)

        # 现金不足以发薪时必须拦截（收银台仅 100.00）
        cash_hire = manager.services.invoke(
            cafe_dom.CafeCounterService,
            "hire_federated_barista",
            person_id="P-CASH",
            barista_name="余额校验员工",
            hourly_wage=Decimal("20.00"),
        ).return_value
        with pytest.raises(InvariantError) as exc_nocash:
            manager.services.invoke(
                cafe_dom.CafeCounterService,
                "remit_barista_wage",
                register_id=reg_id,
                assignment_id=cash_hire["聘任单编号"],
                amount=Decimal("150.00"),
            )
        assert exc_nocash.value.code == "INSUFFICIENT_REGISTER_CASH"
    finally:
        cafe_rt.close()


def test_public_self_place_order_without_internal_register_id_and_price_lock() -> None:
    """公开顾客/柜台 AI 严禁依赖内部 register_id、menu_item_id 或篡改 price，参数面仅保留饮品名与顾客称呼。"""
    cafe_rt = build_runtime()
    try:
        public_sdk = cafe_rt.osdk(Actor(actor_id="ext:visitor_01", role="CustomerSelfServiceRole"))
        # 门店尚未开台时下单 -> 友好提示 REGISTER_NOT_OPEN
        with pytest.raises(InvariantError) as exc_unopen:
            public_sdk.services.invoke(
                cafe_dom.CafePublicService,
                "self_place_order",
                customer_name="谷词",
                drink_name="冰美式",
            )
        assert exc_unopen.value.code == "REGISTER_NOT_OPEN"

        # 店长开台后，纯公开视角仅凭饮品名与顾客称呼下单，强制按官方菜单价计费
        manager = cafe_rt.osdk(Actor(actor_id="human:manager_default", role="StoreManagerRole"))
        manager.services.invoke(
            cafe_dom.CafeCounterService,
            "open_register",
            shop_name="巷口极简咖啡店",
            opening_cash=Decimal("100.00"),
        )
        menu = public_sdk.services.invoke(cafe_dom.CafePublicService, "list_public_menu")
        assert len(menu) == 5

        ord_res = public_sdk.services.invoke(
            cafe_dom.CafePublicService,
            "self_place_order",
            customer_name="谷词",
            drink_name="冰美式",
        ).return_value
        assert ord_res["饮品名称"] == "冰美式"
        assert ord_res["金额（元）"] == "22.00"
        assert ord_res["订单状态"] == "待制作"

        # 验证对外指引与接口签名不再暴露内部英文标识
        import inspect

        sig_params = set(inspect.signature(cafe_dom.CafePublicService.self_place_order).parameters.keys())
        assert sig_params == {"self", "tx", "drink_name", "customer_name"}

        guide_doc = cafe_dom.CustomerSelfServiceRole.guide.__doc__ or ""
        for forbidden in ("list_public_menu", "self_place_order", "query_order_status", "register_id", "customer_name", "menu_item_id", "drink_name"):
            assert forbidden not in guide_doc

        # 验证 clock_out 必填核定工时且无危险的 8.00 默认值
        clock_out_param = inspect.signature(cafe_dom.CafeCounterService.clock_out).parameters["clocked_in_hours"]
        assert clock_out_param.default is inspect.Parameter.empty

        status = public_sdk.services.invoke(
            cafe_dom.CafePublicService,
            "query_order_status",
            order_id=ord_res["订单编号"],
        )
        assert status["顾客称呼"] == "谷词"
        assert status["金额（元）"] == "22.00"
        assert status["订单状态"] == "待制作"

        # 点非在售菜单饮品必须被拦截
        with pytest.raises(InvariantError) as exc_nomenu:
            public_sdk.services.invoke(
                cafe_dom.CafePublicService,
                "self_place_order",
                customer_name="谷词",
                drink_name="不存在的神秘饮品",
            )
        assert exc_nomenu.value.code == "PUBLIC_MENU_ITEM_REQUIRED"
    finally:
        cafe_rt.close()


def test_mini_cafe_declared_kpis_role_isolation_and_workbench_strip(tmp_path: Path) -> None:
    """验证咖啡店声明式只读 KPI：店长/咖啡师按岗位严格隔离，工作台直接渲染显式 KPI 且从只读工具中去重。"""
    from openontology.mcp.m0_tools import create_m0_mcp_server

    db_path = tmp_path / "cafe_kpi.sqlite3"
    cafe_rt = build_runtime(db_url=f"sqlite:///{db_path}")
    try:
        manager = cafe_rt.osdk(Actor(actor_id="human:manager_default", role="StoreManagerRole"))
        public_sdk = cafe_rt.osdk(Actor(actor_id="ext:visitor", role="CustomerSelfServiceRole"))
        reg_id = manager.services.invoke(
            cafe_dom.CafeCounterService,
            "open_register",
            shop_name="巷口极简咖啡店",
            opening_cash=Decimal("1000.00"),
        ).return_value["收银台编号"]
        manager.services.invoke(
            cafe_dom.CafeCounterService,
            "hire_federated_barista",
            person_id="P-KPI",
            barista_name="指标测试咖啡师",
            hourly_wage=Decimal("25.00"),
        )
        barista = cafe_rt.osdk(Actor(actor_id="person:P-KPI", role="BaristaRole"))
        barista.services.invoke(cafe_dom.CafeCounterService, "clock_in", register_id=reg_id)

        # 下 3 单：1 单出杯收银（22 元），1 单待制作（28 元），1 单取消（35 元）
        o1 = public_sdk.services.invoke(
            cafe_dom.CafePublicService, "self_place_order", drink_name="冰美式", customer_name="甲"
        ).return_value["订单编号"]
        public_sdk.services.invoke(
            cafe_dom.CafePublicService, "self_place_order", drink_name="热拿铁", customer_name="乙"
        )
        o3 = public_sdk.services.invoke(
            cafe_dom.CafePublicService, "self_place_order", drink_name="燕麦拿铁", customer_name="丙"
        ).return_value["订单编号"]
        barista.services.invoke(cafe_dom.CafeCounterService, "brew_and_serve", order_id=o1)
        barista.services.invoke(cafe_dom.CafeCounterService, "cancel_order", order_id=o3, reason="顾客改单")
        barista.services.invoke(cafe_dom.CafeCounterService, "clock_out", clocked_in_hours=Decimal("4.00"))

        # 1) 店长视角 KPI 精确值
        assert manager.services.invoke(cafe_dom.CafeCounterService, "kpi_cash_balance") == Decimal("1022.00")
        assert manager.services.invoke(cafe_dom.CafeCounterService, "kpi_net_revenue") == Decimal("22.00")
        assert manager.services.invoke(cafe_dom.CafeCounterService, "kpi_active_baristas") == 1
        assert manager.services.invoke(cafe_dom.CafeCounterService, "kpi_pending_payroll_shifts") == 1

        # 2) 咖啡师视角 KPI 精确值 & 最小权限拦截
        assert barista.services.invoke(cafe_dom.CafeCounterService, "kpi_pending_orders") == 1
        assert barista.services.invoke(cafe_dom.CafeCounterService, "kpi_served_cups") == 1
        assert barista.services.invoke(cafe_dom.CafeCounterService, "kpi_order_fulfillment_rate") == Decimal("50.0")
        with pytest.raises(PermissionDeniedError):
            barista.services.invoke(cafe_dom.CafeCounterService, "kpi_cash_balance")
        with pytest.raises(PermissionDeniedError):
            public_sdk.services.invoke(cafe_dom.CafeCounterService, "kpi_pending_orders")
    finally:
        cafe_rt.close()

    # 3) M0 工作台卡片端到端验证：显式 KPI 接管 + 去重 + 可点击/静态区分
    rt_path = str(Path(__file__).resolve().parents[1] / "runtime" / "clockin_demo_runtime.py")
    srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "sessions.json")
    try:
        s_mgr = srv.call_tool(
            "open_session",
            {
                "runtime_module": rt_path,
                "db_path": str(db_path),
                "role": "StoreManagerRole",
                "actor_id": "human:manager_default",
                "mode": "live",
                "emit_cards": True,
            },
        )
        assert s_mgr["ok"], s_mgr
        d_mgr = s_mgr["data"]["card"]["payload"]["dashboard"]
        k_mgr = d_mgr["kpi_strip"]
        assert [k["label"] for k in k_mgr] == ["当前现金余额", "净营业收入", "在岗咖啡师", "待核薪班次"]
        assert [k["formatted_value"] for k in k_mgr] == ["¥1,022.00", "¥22.00", "1 人", "1 班"]
        assert all(k.get("source") == "declared" for k in k_mgr)
        assert all(k.get("entity") for k in k_mgr)
        mgr_sec = {r["operation"] for r in d_mgr["secondary_readonly"]}
        assert not (mgr_sec & {"kpi_cash_balance", "kpi_net_revenue", "kpi_active_baristas", "kpi_pending_payroll_shifts"})

        s_bar = srv.call_tool(
            "open_session",
            {
                "runtime_module": rt_path,
                "db_path": str(db_path),
                "role": "BaristaRole",
                "actor_id": "person:P-KPI",
                "mode": "live",
                "emit_cards": True,
            },
        )
        assert s_bar["ok"], s_bar
        d_bar = s_bar["data"]["card"]["payload"]["dashboard"]
        k_bar = d_bar["kpi_strip"]
        assert [k["label"] for k in k_bar] == ["待制作订单", "有效出杯数", "出杯履约率"]
        assert [k["formatted_value"] for k in k_bar] == ["1 单", "1 杯", "50%"]
        assert k_bar[0]["entity"] == "CoffeeOrder"
        assert k_bar[1]["entity"] == "CoffeeOrder"
        assert k_bar[2]["entity"] == ""
    finally:
        srv.session_manager.close_all()


def test_virtual_society_bidirectional_monetary_closed_loop_quadruple_entry_conservation(tmp_path: Path) -> None:
    """验证虚拟社会宏观四式记账闭环（自然人 ↔ 咖啡店双向货币守恒，全程偏差 0.00 元）：
    - 未授权伪造付款码拦截（零扣款、零虚增营收）；
    - 李四签发消费付款码买咖啡（人->企）+ 咖啡师出杯不重复入账；
    - 张三打卡发薪（企->人）→ 张三用刚赚的工资签发付款码买咖啡（人->企）闭合价值循环；
    - 付款码超限与主动撤销拦截；
    - 钱包订单退单跨世界原路退款（企->人）；
    - 自然人世界个人/管理员只读 KPI 与 RLS 隔离校验。
    """
    from openontology_stdlib.l1.natural_person import PersonBalanceSheet, PersonPaymentAuth

    relay_path = tmp_path / "society_relay.sqlite3"
    np_rt = build_natural_person_runtime(
        db_url=f"sqlite:///{tmp_path / 'np.sqlite3'}",
        relay_db_path=relay_path,
    )
    cafe_rt = build_runtime(
        db_url=f"sqlite:///{tmp_path / 'cafe.sqlite3'}",
        relay_db_path=relay_path,
    )
    try:
        steward = np_rt.osdk(Actor(actor_id="human:registry_steward", role="PersonRegistrySteward"))
        manager = cafe_rt.osdk(Actor(actor_id="human:manager_default", role="StoreManagerRole"))
        public_sdk = cafe_rt.osdk(Actor(actor_id="public:guest", role="CustomerSelfServiceRole"))
        admin_cafe = cafe_rt.osdk(Actor(actor_id="system:check", role="admin", unmasked=True))
        admin_np = np_rt.osdk(Actor(actor_id="system:check", role="admin", unmasked=True))

        # 初始总货币量 M0 = 1000.00 (咖啡店) + 200.00 (张三) + 100.00 (李四) = 1300.00 元
        reg_id = manager.services.invoke(
            cafe_dom.CafeCounterService,
            "open_register",
            shop_name="巷口极简咖啡店",
            opening_cash=Decimal("1000.00"),
        ).return_value["收银台编号"]
        steward.services.invoke(
            NaturalPersonService, "register_person", person_id="P-ZHANG", full_name="张三", initial_deposit=Decimal("200.00")
        )
        steward.services.invoke(
            NaturalPersonService, "register_person", person_id="P-LI", full_name="李四", initial_deposit=Decimal("100.00")
        )

        zhang_np = np_rt.osdk(
            Actor(actor_id="person:P-ZHANG", role="NaturalPersonRole", rls_tags={"person_id": "P-ZHANG"})
        )
        li_np = np_rt.osdk(
            Actor(actor_id="person:P-LI", role="NaturalPersonRole", rls_tags={"person_id": "P-LI"})
        )

        def _assert_society_conservation() -> tuple[Decimal, Decimal, Decimal]:
            reg = admin_cafe.objects(cafe_dom.CafeRegister).get(reg_id)
            bs_z = admin_np.objects(PersonBalanceSheet).get("P-ZHANG")
            bs_l = admin_np.objects(PersonBalanceSheet).get("P-LI")
            assert reg is not None and bs_z is not None and bs_l is not None
            total = reg.cash_balance + reg.wages_in_transit + bs_z.deposit_balance + bs_l.deposit_balance
            assert total == Decimal("1300.00"), f"社会总货币守恒破坏：{total} != 1300.00"
            return reg.cash_balance, bs_z.deposit_balance, bs_l.deposit_balance

        assert _assert_society_conservation() == (Decimal("1000.00"), Decimal("200.00"), Decimal("100.00"))

        # 1) 陌生人冒充张三乱填付款码 -> 明确拒扣，订单自动取消，三方余额零变动
        bad_ord = public_sdk.services.invoke(
            cafe_dom.CafePublicService,
            "self_place_wallet_order",
            drink_name="冰美式",
            payer_person_id="P-ZHANG",
            payment_auth_code="PAYAUTH-FORGED",
            customer_name="冒充者",
        ).return_value
        assert admin_cafe.objects(cafe_dom.WalletOrderSettlement).get(bad_ord["钱包清算单号"]).status == "PAYMENT_FAILED"
        assert admin_cafe.objects(cafe_dom.CoffeeOrder).get(bad_ord["订单编号"]).status == "CANCELLED"
        assert _assert_society_conservation() == (Decimal("1000.00"), Decimal("200.00"), Decimal("100.00"))

        # 2) 聘任张三并上班打卡
        manager.services.invoke(
            cafe_dom.CafeCounterService,
            "hire_federated_barista",
            person_id="P-ZHANG",
            barista_name="张三",
            hourly_wage=Decimal("25.00"),
        )
        zhang_cafe = cafe_rt.osdk(Actor(actor_id="person:P-ZHANG", role="BaristaRole"))
        shift_id = zhang_cafe.services.invoke(
            cafe_dom.CafeCounterService, "clock_in", register_id=reg_id, commission_per_cup=Decimal("5.00")
        ).return_value["考勤班次单号"]

        # 3) 李四本人签发消费付款码（限额 100 元），在咖啡店点「热拿铁」(28 元) -> 实时扣款入账；张三出杯不重复加账
        li_auth = li_np.services.invoke(
            NaturalPersonService, "issue_payment_auth", authorized_amount=Decimal("100.00"), merchant_hint="巷口极简咖啡店"
        ).return_value["付款授权码"]
        li_ord = public_sdk.services.invoke(
            cafe_dom.CafePublicService,
            "self_place_wallet_order",
            drink_name="热拿铁",
            payer_person_id="P-LI",
            payment_auth_code=li_auth,
            customer_name="李四",
        ).return_value
        assert admin_cafe.objects(cafe_dom.WalletOrderSettlement).get(li_ord["钱包清算单号"]).status == "SETTLED"
        assert _assert_society_conservation() == (Decimal("1028.00"), Decimal("200.00"), Decimal("72.00"))

        zhang_cafe.services.invoke(cafe_dom.CafeCounterService, "brew_and_serve", order_id=li_ord["订单编号"])
        # 出杯不得重复记收银现金！
        assert _assert_society_conservation() == (Decimal("1028.00"), Decimal("200.00"), Decimal("72.00"))

        # 4) 张三下班打卡（4h * 25 + 1杯 * 5 = 105.00 元）-> 店长跨世界发薪清算（企 -> 人）
        zhang_cafe.services.invoke(
            cafe_dom.CafeCounterService, "clock_out", shift_id=shift_id, clocked_in_hours=Decimal("4.00")
        )
        manager.services.invoke(cafe_dom.CafeCounterService, "remit_shift_wage", shift_id=shift_id)
        assert _assert_society_conservation() == (Decimal("923.00"), Decimal("305.00"), Decimal("72.00"))

        # 5) 闭环回流：张三用刚赚的工资签发付款码（限额 100 元）自购「手冲瑰夏」(68.00 元)（人 -> 企）
        zhang_auth = zhang_np.services.invoke(
            NaturalPersonService, "issue_payment_auth", authorized_amount=Decimal("100.00"), merchant_hint="巷口极简咖啡店"
        ).return_value["付款授权码"]
        z_ord = public_sdk.services.invoke(
            cafe_dom.CafePublicService,
            "self_place_wallet_order",
            drink_name="手冲瑰夏",
            payer_person_id="P-ZHANG",
            payment_auth_code=zhang_auth,
            customer_name="张三",
        ).return_value
        assert admin_cafe.objects(cafe_dom.WalletOrderSettlement).get(z_ord["钱包清算单号"]).status == "SETTLED"
        assert _assert_society_conservation() == (Decimal("991.00"), Decimal("237.00"), Decimal("72.00"))

        # 6) 同一付款码仅剩 32.00 元，再点 68.00 元必须被拒；撤销后再点 22.00 元也必须被拒
        over_ord = public_sdk.services.invoke(
            cafe_dom.CafePublicService,
            "self_place_wallet_order",
            drink_name="手冲瑰夏",
            payer_person_id="P-ZHANG",
            payment_auth_code=zhang_auth,
            customer_name="张三",
        ).return_value
        assert admin_cafe.objects(cafe_dom.WalletOrderSettlement).get(over_ord["钱包清算单号"]).status == "PAYMENT_FAILED"
        assert _assert_society_conservation() == (Decimal("991.00"), Decimal("237.00"), Decimal("72.00"))

        zhang_np.actions.invoke("PersonPaymentAuth.revoke", auth_code=zhang_auth)
        assert zhang_np.objects(PersonPaymentAuth).get(zhang_auth).status == "REVOKED"
        rev_ord = public_sdk.services.invoke(
            cafe_dom.CafePublicService,
            "self_place_wallet_order",
            drink_name="冰美式",
            payer_person_id="P-ZHANG",
            payment_auth_code=zhang_auth,
            customer_name="张三",
        ).return_value
        assert admin_cafe.objects(cafe_dom.WalletOrderSettlement).get(rev_ord["钱包清算单号"]).status == "PAYMENT_FAILED"
        assert _assert_society_conservation() == (Decimal("991.00"), Decimal("237.00"), Decimal("72.00"))

        # 7) 张三重新打卡并出杯自购单，随后办理退单退款 -> 款项经中继原路退回张三个人存款，社会守恒依旧 1300.00
        zhang_cafe.services.invoke(cafe_dom.CafeCounterService, "clock_in", register_id=reg_id)
        zhang_cafe.services.invoke(cafe_dom.CafeCounterService, "brew_and_serve", order_id=z_ord["订单编号"])
        assert _assert_society_conservation() == (Decimal("991.00"), Decimal("237.00"), Decimal("72.00"))
        zhang_cafe.services.invoke(
            cafe_dom.CafeCounterService, "refund_order", order_id=z_ord["订单编号"], reason="口感不符申请原路退款"
        )
        assert admin_cafe.objects(cafe_dom.WalletOrderSettlement).get(z_ord["钱包清算单号"]).status == "REFUNDED"
        assert _assert_society_conservation() == (Decimal("923.00"), Decimal("305.00"), Decimal("72.00"))

        # 8) 自然人世界个人/管理员声明式 KPI 隔离校验
        assert zhang_np.services.invoke(NaturalPersonService, "kpi_person_deposit") == Decimal("305.00")
        assert zhang_np.services.invoke(NaturalPersonService, "kpi_person_net_worth") == Decimal("305.00")
        assert zhang_np.services.invoke(NaturalPersonService, "kpi_active_employments") == 1
        assert zhang_np.services.invoke(NaturalPersonService, "kpi_active_payment_auths") == 0
        assert li_np.services.invoke(NaturalPersonService, "kpi_person_deposit") == Decimal("72.00")
        assert li_np.services.invoke(NaturalPersonService, "kpi_active_payment_auths") == 1
        assert steward.services.invoke(NaturalPersonService, "kpi_registered_persons") == 2
        assert steward.services.invoke(NaturalPersonService, "kpi_society_active_employments") == 1

        # 9) 验证共享中继脱敏清算流水中的资金净流向（pull 消费收款为 自然人 -> 咖啡店；push 发薪/退款为 咖啡店 -> 自然人，且零泄露授权码）
        relay_summary = SQLiteFederationRelay(relay_path).summarize_messages(limit=30)
        flows = relay_summary["flows"]
        pull_flows = [f for f in flows if f.get("operation") == "collect_customer_payment" and f.get("status") == "delivered"]
        push_flows = [f for f in flows if f.get("operation") in ("receive_payroll_credit", "refund_customer_payment") and f.get("status") == "delivered"]
        assert len(pull_flows) == 2
        assert all(
            f.get("flow_direction") == "pull"
            and f.get("payer_world_uri", "").startswith("world://std_natural_person/")
            and f.get("payee_world_uri") == cafe_rt.world_uri
            for f in pull_flows
        ), pull_flows
        assert len(push_flows) == 2
        assert all(
            f.get("flow_direction") == "push"
            and f.get("payer_world_uri") == cafe_rt.world_uri
            and f.get("payee_world_uri") == "world://std_natural_person/P-ZHANG"
            for f in push_flows
        ), push_flows
        assert all("payment_auth_code" not in f and "PAYAUTH-" not in str(f) for f in flows)
    finally:
        np_rt.close()
        cafe_rt.close()
