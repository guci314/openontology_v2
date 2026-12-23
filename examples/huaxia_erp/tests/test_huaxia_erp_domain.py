"""华夏进销存财一体化闭环纯领域单元测试与 RFC-0004 纯净模块化回归门禁（零外部数据库/网络依赖）。"""

from __future__ import annotations

import inspect
import re
from decimal import Decimal
from pathlib import Path

import pytest

from openontology import Actor, InvariantError
from openontology.mcp.builder_tools import check_pim_gates, inspect_ontology
from openontology.runtime import OntologyRuntime

from examples.huaxia_erp import domain as dom

DOMAIN_PATH = str(Path(dom.__file__).resolve())


def _setup_runtime():
    rt = OntologyRuntime(dom.huaxia_erp, db_url="sqlite:///:memory:", auto_dispatch=False)
    ops = rt.osdk(Actor(actor_id="human:ops_zhao", role="OperationsManager"))
    buyer = rt.osdk(Actor(actor_id="human:buyer_lin", role="ProcurementSpecialist"))
    sales = rt.osdk(Actor(actor_id="human:sales_zhou", role="SalesSpecialist"))
    wh = rt.osdk(Actor(actor_id="human:wh_sun", role="WarehouseKeeper"))
    fin = rt.osdk(Actor(actor_id="human:fin_wu", role="FinanceAccountant"))
    approver = rt.osdk(Actor(actor_id="organ:director_wang", role="ApprovalDirectorOrgan"))

    ops.services.invoke(
        dom.MasterDataService,
        "register_warehouse",
        warehouse_id="WH-MAIN",
        code="CK001",
        name="华东总仓",
        address="上海市嘉定区物流园1号",
        is_default=True,
    )
    ops.services.invoke(
        dom.MasterDataService,
        "register_warehouse",
        warehouse_id="WH-BRANCH",
        code="CK002",
        name="华南分仓",
        address="广州市黄埔区物流园2号",
        is_default=False,
    )
    ops.services.invoke(
        dom.MasterDataService,
        "register_product",
        product_id="PRD-A",
        barcode="690100000001",
        name="工业级变频电机",
        spec="3.0kW",
        unit="台",
        ref_sale_price=Decimal("800.00"),
        min_sale_price=Decimal("700.00"),
        ref_purchase_cost=Decimal("500.00"),
    )
    ops.services.invoke(
        dom.MasterDataService,
        "register_partner",
        partner_id="SUP-1",
        code="GYS001",
        name="长三角机电供应有限公司",
        partner_type="supplier",
        contact_name="李经理",
        contact_phone="13800138001",
    )
    ops.services.invoke(
        dom.MasterDataService,
        "register_partner",
        partner_id="CUS-1",
        code="KH001",
        name="华兴智能装备有限公司",
        partner_type="customer",
        contact_name="陈总",
        contact_phone="13900139001",
    )
    ops.services.invoke(
        dom.MasterDataService,
        "register_settlement_account",
        account_id="ACC-BANK",
        account_no="ZH001",
        name="工商银行基本户",
        opening_balance=Decimal("10000.00"),
        is_default=True,
    )
    ops.services.invoke(
        dom.MasterDataService,
        "register_settlement_account",
        account_id="ACC-CASH",
        account_no="ZH002",
        name="备用金账户",
        opening_balance=Decimal("2000.00"),
        is_default=False,
    )
    return rt, ops, buyer, sales, wh, fin, approver


def test_pim_gates_purity_modules_and_mermaid_projections() -> None:
    """RFC-0004 纯净模块化门禁：0 违规、0 同步污染告警、5 个业务模块、4 条 L2 价值流、0 遗留 ERP 同步接口。"""
    gate_res = check_pim_gates(DOMAIN_PATH, check_subprocess_isolation=True)
    assert gate_res["passed"] is True, gate_res["violations"]
    assert gate_res["violations"] == []
    assert gate_res["warnings"] == [], f"纯业务蓝图不得残留任何同步污染或规范告警: {gate_res['warnings']}"

    ins = inspect_ontology(DOMAIN_PATH)
    assert set(ins["modules"].keys()) == {"master_data", "procurement", "sales", "warehouse", "finance"}
    assert set(ins["flows"].keys()) == {"purchase_flow", "sales_flow", "transfer_flow", "finance_flow"}

    for entity_name in (
        "Product",
        "Warehouse",
        "Partner",
        "SettlementAccount",
        "WarehouseStock",
        "PurchaseOrder",
        "PurchaseOrderLine",
        "PurchaseStockDoc",
        "PurchaseStockLine",
        "SalesOrder",
        "SalesOrderLine",
        "SalesStockDoc",
        "SalesStockLine",
        "StockTransferDoc",
        "FinanceVoucher",
        "ApprovalTask",
        "ReplenishmentTask",
    ):
        assert entity_name in ins["entities"]

    # 宪法 #6（PSM 透明）：遗留 ERP 同步接口、同步字段与孪生动作全部清零
    assert ins["service_interfaces"] == {}
    assert "ApprovalDirectorOrgan" in ins["agent_interfaces"]
    forbidden_fields = {"external_id", "external_doc_no", "sync_status", "sync_revision"}
    for ename, ecls in dom.huaxia_erp.entities.items():
        overlap = forbidden_fields.intersection(ecls.__oo_fields__.keys())
        assert not overlap, f"{ename} 残留底层同步字段: {overlap}"
    for aname in dom.huaxia_erp.actions:
        assert "record_external_doc_no" not in aname
        assert "mark_external_unaudited" not in aname
        assert "_from_external" not in aname
        assert "trigger_master_data_refresh" not in aname

    # 上位分类（master / ledger / document）全显式声明
    for ename in ("Product", "Warehouse", "Partner", "SettlementAccount"):
        assert dom.huaxia_erp.resolve_entity_kind(ename) == "master"
    assert dom.huaxia_erp.resolve_entity_kind("WarehouseStock") == "ledger"
    for ename in (
        "PurchaseOrder",
        "PurchaseOrderLine",
        "PurchaseStockDoc",
        "PurchaseStockLine",
        "SalesOrder",
        "SalesOrderLine",
        "SalesStockDoc",
        "SalesStockLine",
        "StockTransferDoc",
        "FinanceVoucher",
    ):
        assert dom.huaxia_erp.resolve_entity_kind(ename) == "document"

    for role_name in (
        "ProcurementSpecialist",
        "SalesSpecialist",
        "WarehouseKeeper",
        "FinanceAccountant",
        "OperationsManager",
    ):
        assert role_name in ins["roles"]

    m = ins["mermaid"]
    assert "MOD_master_data" in m["module_overview"]
    assert "MOD_finance" in m["module_overview"]
    assert "等4类<br/>类" not in m["module_overview"]
    assert "外部审批主管收件箱" in m["service_boundary"]
    assert "外部企业资源计划系统接口" not in m["service_boundary"]
    assert "ExternalErpGateway" not in m["service_boundary"]
    assert "VS_EXT_ApprovalDirectorOrgan" in m["value_stream_overview"]
    assert "MASTER_GOV" in m["master_data_governance"]
    assert set(m["process_flows"].keys()) == {"purchase_flow", "sales_flow", "transfer_flow", "finance_flow"}
    for flow_name, flow_view in m["process_flows"].items():
        assert flow_view["node_count"] <= 15, f"{flow_name} 超过 15 节点上限: {flow_view['node_count']}"
    assert set(m["module_class_diagrams"].keys()) == {"master_data", "procurement", "sales", "warehouse", "finance"}
    assert "<<外部模块 · 基础档案与台账>>" in m["module_class_diagrams"]["procurement"]


def test_regression_p0_doc_type_param_hints_and_schema_no_collision() -> None:
    """P0 回归门禁：销售出入库单与采购出入库单的枚举下拉选项严禁同名冲突，且全量汉化。"""
    onto = dom.huaxia_erp

    sales_aspec = onto.actions["SalesService.create_sales_stock_doc"]
    sales_hints = onto.infer_action_param_hints(sales_aspec)
    sales_schema = sales_aspec.json_schema()["properties"]
    assert sales_hints["sales_doc_type"]["choices"] == ["sales_out", "sales_return"]
    assert "purchase_in" not in sales_hints["sales_doc_type"]["choices"]
    assert sales_hints["sales_doc_type"]["choice_labels"] == {
        "sales_out": "销售出库",
        "sales_return": "销售退货",
    }
    assert sales_schema["sales_doc_type"]["enum"] == ["sales_out", "sales_return"]

    purch_aspec = onto.actions["ProcurementService.create_purchase_stock_doc"]
    purch_hints = onto.infer_action_param_hints(purch_aspec)
    purch_schema = purch_aspec.json_schema()["properties"]
    assert purch_hints["purchase_doc_type"]["choices"] == ["purchase_in", "purchase_return"]
    assert purch_hints["purchase_doc_type"]["choice_labels"] == {
        "purchase_in": "采购入库",
        "purchase_return": "采购退货",
    }
    assert purch_schema["purchase_doc_type"]["enum"] == ["purchase_in", "purchase_return"]

    partner_aspec = onto.actions["MasterDataService.register_partner"]
    partner_hints = onto.infer_action_param_hints(partner_aspec)
    assert partner_hints["partner_type"]["choices"] == ["supplier", "customer", "both"]
    assert partner_hints["partner_type"]["choice_labels"] == {
        "supplier": "供应商",
        "customer": "客户",
        "both": "兼营",
    }


def test_regression_p1_product_price_order_and_no_bool_price_fields() -> None:
    """P1 回归门禁：Product 首选价格字段必须为参考销售价且采购成本不以 _price 结尾；任何实体不得有布尔型 *_price 字段。"""
    product_fields = list(dom.Product.__oo_fields__.keys())
    price_fields = [name for name in product_fields if name == "price" or name.endswith("_price")]
    assert price_fields[0] == "ref_sale_price"
    assert "ref_purchase_cost" in product_fields
    assert not any(name.endswith("_purchase_price") for name in product_fields)

    so_fields = list(dom.SalesOrder.__oo_fields__.keys())
    assert "needs_special_approval" in so_fields
    assert [name for name in so_fields if name == "price" or name.endswith("_price")] == []

    for ent_name, ent_cls in dom.huaxia_erp.entities.items():
        for fname, fmeta in ent_cls.__oo_fields__.items():
            if fname == "price" or fname.endswith("_price"):
                assert fmeta.python_type is not bool, f"{ent_name}.{fname} 不得为 bool 类型"


def test_regression_p1_pure_pim_unaudit_and_reaudit_zero_sync_leakage() -> None:
    """P1 回归门禁：6 类业务单据在纯领域态完成审核 -> 反审核 -> 重审闭环，且严禁在 PIM 层暂存任何外部同步指令。"""
    rt, ops, buyer, sales, wh, fin, _approver = _setup_runtime()
    try:
        # 1) 采购订单：提交 -> 反审核 -> 重提
        po_id = buyer.services.invoke(
            dom.ProcurementService,
            "create_purchase_order",
            supplier_id="SUP-1",
            warehouse_id="WH-MAIN",
            lines=[{"product_id": "PRD-A", "qty": "4", "buy_rate": "500.00"}],
        ).return_value["doc_id"]
        sub_res = buyer.objects(dom.PurchaseOrder).call(po_id, "submit")
        assert sub_res.staged_outbox == ()
        assert buyer.objects(dom.PurchaseOrder).get(po_id).status == "approved"

        un_res = ops.objects(dom.PurchaseOrder).call(po_id, "unaudit")
        assert un_res.staged_outbox == ()
        assert buyer.objects(dom.PurchaseOrder).get(po_id).status == "draft"

        resub_res = buyer.objects(dom.PurchaseOrder).call(po_id, "submit")
        assert resub_res.staged_outbox == ()
        assert buyer.objects(dom.PurchaseOrder).get(po_id).status == "approved"

        # 2) 采购入库单：审核 -> 反审核 -> 重审
        pin_id = wh.services.invoke(
            dom.ProcurementService,
            "create_purchase_stock_doc",
            purchase_doc_type="purchase_in",
            supplier_id="SUP-1",
            warehouse_id="WH-MAIN",
            po_id=po_id,
            lines=[{"product_id": "PRD-A", "qty": "4", "buy_rate": "500.00"}],
        ).return_value["doc_id"]
        assert wh.objects(dom.PurchaseStockDoc).call(pin_id, "audit").staged_outbox == ()
        assert wh.objects(dom.PurchaseStockDoc).call(pin_id, "unaudit").staged_outbox == ()
        assert wh.objects(dom.PurchaseStockDoc).get(pin_id).status == "draft"
        assert wh.objects(dom.PurchaseStockDoc).call(pin_id, "audit").staged_outbox == ()
        assert wh.objects(dom.PurchaseStockDoc).get(pin_id).status == "audited"

        # 3) 销售订单 + 销售出库单 + 仓间调拨单 + 财务单据
        so_id = sales.services.invoke(
            dom.SalesService,
            "create_sales_order",
            customer_id="CUS-1",
            warehouse_id="WH-MAIN",
            lines=[{"product_id": "PRD-A", "qty": "2", "unit_price": "800.00"}],
        ).return_value["doc_id"]
        assert sales.objects(dom.SalesOrder).call(so_id, "submit").staged_outbox == ()
        assert ops.objects(dom.SalesOrder).call(so_id, "unaudit").staged_outbox == ()
        assert sales.objects(dom.SalesOrder).call(so_id, "submit").staged_outbox == ()
        assert sales.objects(dom.SalesOrder).get(so_id).status == "approved"

        sout_id = wh.services.invoke(
            dom.SalesService,
            "create_sales_stock_doc",
            sales_doc_type="sales_out",
            customer_id="CUS-1",
            warehouse_id="WH-MAIN",
            so_id=so_id,
            lines=[{"product_id": "PRD-A", "qty": "2", "unit_price": "800.00"}],
        ).return_value["doc_id"]
        assert wh.objects(dom.SalesStockDoc).call(sout_id, "audit").staged_outbox == ()
        assert wh.objects(dom.SalesStockDoc).call(sout_id, "unaudit").staged_outbox == ()
        assert wh.objects(dom.SalesStockDoc).call(sout_id, "audit").staged_outbox == ()
        assert wh.objects(dom.SalesStockDoc).get(sout_id).status == "audited"

        trf_id = wh.services.invoke(
            dom.WarehouseService,
            "create_stock_transfer",
            from_warehouse_id="WH-MAIN",
            to_warehouse_id="WH-BRANCH",
            product_id="PRD-A",
            qty=Decimal("1"),
        ).return_value["transfer_id"]
        assert wh.objects(dom.StockTransferDoc).call(trf_id, "audit").staged_outbox == ()
        assert wh.objects(dom.StockTransferDoc).call(trf_id, "unaudit").staged_outbox == ()
        assert wh.objects(dom.StockTransferDoc).call(trf_id, "audit").staged_outbox == ()
        assert wh.objects(dom.StockTransferDoc).get(trf_id).status == "audited"

        v_id = fin.services.invoke(
            dom.FinanceService,
            "create_customer_receipt",
            customer_id="CUS-1",
            account_id="ACC-BANK",
            amount=Decimal("1000.00"),
            related_sales_doc_id=sout_id,
        ).return_value["voucher_id"]
        assert fin.objects(dom.FinanceVoucher).call(v_id, "audit").staged_outbox == ()
        assert fin.objects(dom.FinanceVoucher).call(v_id, "unaudit").staged_outbox == ()
        assert fin.objects(dom.FinanceVoucher).call(v_id, "audit").staged_outbox == ()
        assert fin.objects(dom.FinanceVoucher).get(v_id).status == "audited"
    finally:
        rt.close()


def test_regression_p2_ref_dropdown_hints_and_chinese_workitem_payloads() -> None:
    """P2 回归门禁：全部关联编号均为 Ref 下拉框且关联订单排在明细之前；审批与补货待办全中文无英文代码键。"""
    onto = dom.huaxia_erp

    # 1) 验证 Ref 下拉框提示完备
    trf_hints = onto.infer_action_param_hints(onto.actions["FinanceService.create_internal_transfer"])
    assert trf_hints["account_id"]["ref_entity"] == "SettlementAccount"
    assert trf_hints["target_account_id"]["ref_entity"] == "SettlementAccount"

    rec_hints = onto.infer_action_param_hints(onto.actions["FinanceService.create_customer_receipt"])
    assert rec_hints["customer_id"]["ref_entity"] == "Partner"
    assert rec_hints["account_id"]["ref_entity"] == "SettlementAccount"
    assert rec_hints["related_sales_doc_id"]["ref_entity"] == "SalesStockDoc"

    pay_hints = onto.infer_action_param_hints(onto.actions["FinanceService.create_supplier_payment"])
    assert pay_hints["supplier_id"]["ref_entity"] == "Partner"
    assert pay_hints["account_id"]["ref_entity"] == "SettlementAccount"
    assert pay_hints["related_purchase_doc_id"]["ref_entity"] == "PurchaseStockDoc"

    pstock_hints = onto.infer_action_param_hints(onto.actions["ProcurementService.create_purchase_stock_doc"])
    assert pstock_hints["po_id"]["ref_entity"] == "PurchaseOrder"
    pstock_params = list(inspect.signature(dom.ProcurementService.create_purchase_stock_doc).parameters.keys())
    assert pstock_params.index("po_id") < pstock_params.index("lines")

    sstock_hints = onto.infer_action_param_hints(onto.actions["SalesService.create_sales_stock_doc"])
    assert sstock_hints["so_id"]["ref_entity"] == "SalesOrder"
    sstock_params = list(inspect.signature(dom.SalesService.create_sales_stock_doc).parameters.keys())
    assert sstock_params.index("so_id") < sstock_params.index("lines")

    po_hints = onto.infer_action_param_hints(onto.actions["ProcurementService.create_purchase_order"])
    assert po_hints["source_sales_order_id"]["ref_entity"] == "SalesOrder"

    # 2) 验证审批待办与补货待办 payload 全部使用中文键与自然中文摘要
    rt, ops, buyer, sales, _wh, _fin, approver = _setup_runtime()
    try:
        po_id = buyer.services.invoke(
            dom.ProcurementService,
            "create_purchase_order",
            supplier_id="SUP-1",
            warehouse_id="WH-MAIN",
            lines=[{"product_id": "PRD-A", "qty": "10", "buy_rate": "500.00"}],
        ).return_value["doc_id"]
        po_task_id = buyer.objects(dom.PurchaseOrder).call(po_id, "submit").return_value
        po_task = approver.objects(dom.ApprovalTask).get(po_task_id)
        assert all(not k.isascii() for k in po_task.payload.keys()), po_task.payload
        assert po_task.payload["审批类型"] == "采购订单大额审批"
        assert "工业级变频电机" in po_task.payload["采购明细说明"]

        so_id = sales.services.invoke(
            dom.SalesService,
            "create_sales_order",
            customer_id="CUS-1",
            warehouse_id="WH-MAIN",
            lines=[{"product_id": "PRD-A", "qty": "3", "unit_price": "650.00"}],
        ).return_value["doc_id"]
        so_task_id = sales.objects(dom.SalesOrder).call(so_id, "submit").return_value
        so_task = approver.objects(dom.ApprovalTask).get(so_task_id)
        assert all(not k.isascii() for k in so_task.payload.keys()), so_task.payload
        assert so_task.payload["审批类型"] == "销售订单破价特批"
        assert "低于最低售价" in so_task.payload["破价明细说明"]

        approver.work_items.start(so_task_id)
        approver.work_items.complete(
            so_task_id,
            resolution="同意",
            result_payload={"approved": True, "comment": "同意特批"},
        )
        ops.services.invoke(dom.OperationsService, "apply_approval_receipt", task_id=so_task_id)

        rep_task_id = sales.objects(dom.SalesOrder).call(so_id, "request_replenishment", note="急单补货").return_value
        rep_task = buyer.objects(dom.ReplenishmentTask).get(rep_task_id)
        assert all(not k.isascii() for k in rep_task.payload.keys()), rep_task.payload
        assert rep_task.payload["协作类型"] == "以销定购缺货补货"
        assert "工业级变频电机" in rep_task.payload["缺货明细说明"]
    finally:
        rt.close()


def test_regression_r2_p1_purchase_line_buy_rate_and_auto_cost_fallback() -> None:
    """第 2 轮 P1 回归门禁：采购明细入参严禁含 price/unit_price/unit_cost 字段，留空自动按参考采购成本计价，手填按实填价计价。"""
    price_regex = re.compile(r"(unit_price|price|unit_cost)", re.I)
    purchase_fields = list(dom.PurchaseLineInput.model_fields.keys())
    assert "buy_rate" in purchase_fields
    assert not any(price_regex.search(f) for f in purchase_fields), purchase_fields

    sales_fields = list(dom.SalesLineInput.model_fields.keys())
    assert "unit_price" in sales_fields

    rt, ops, buyer, _sales, wh, _fin, _approver = _setup_runtime()
    try:
        # 1) 采购订单留空 buy_rate -> 必须自动按参考采购成本 500.00 计价（绝非 800.00）
        po_auto = buyer.services.invoke(
            dom.ProcurementService,
            "create_purchase_order",
            supplier_id="SUP-1",
            warehouse_id="WH-MAIN",
            lines=[{"product_id": "PRD-A", "qty": "3"}],
        ).return_value
        assert po_auto["total_amount"] == "1500.00"
        buyer.objects(dom.PurchaseOrder).call(po_auto["doc_id"], "submit")

        # 2) 采购入库单留空 buy_rate -> 自动按 500.00 计价；手填 buy_rate=460.00 -> 按手填价计价
        pin_auto = wh.services.invoke(
            dom.ProcurementService,
            "create_purchase_stock_doc",
            purchase_doc_type="purchase_in",
            supplier_id="SUP-1",
            warehouse_id="WH-MAIN",
            po_id=po_auto["doc_id"],
            lines=[{"product_id": "PRD-A", "qty": "2"}],
        ).return_value
        assert pin_auto["total_amount"] == "1000.00"

        pin_manual = wh.services.invoke(
            dom.ProcurementService,
            "create_purchase_stock_doc",
            purchase_doc_type="purchase_in",
            supplier_id="SUP-1",
            warehouse_id="WH-MAIN",
            po_id=po_auto["doc_id"],
            lines=[{"product_id": "PRD-A", "qty": "1", "buy_rate": "460.00"}],
        ).return_value
        assert pin_manual["total_amount"] == "460.00"

        # 3) 商品未维护参考采购成本且采购员留空 buy_rate -> 明确报错提示手动填写
        ops.services.invoke(
            dom.MasterDataService,
            "register_product",
            product_id="PRD-NOCOST",
            barcode="690100000099",
            name="定制非标件",
            ref_sale_price=Decimal("300.00"),
            min_sale_price=Decimal("250.00"),
            ref_purchase_cost=Decimal("0.00"),
        )
        with pytest.raises(InvariantError) as exc_nocost:
            buyer.services.invoke(
                dom.ProcurementService,
                "create_purchase_order",
                supplier_id="SUP-1",
                warehouse_id="WH-MAIN",
                lines=[{"product_id": "PRD-NOCOST", "qty": "2"}],
            )
        assert exc_nocost.value.code == "MISSING_REF_PURCHASE_COST"
    finally:
        rt.close()


def test_regression_r2_p2_distinct_stock_pks_query_ref_and_special_price_audit() -> None:
    """第 2 轮 P2 回归门禁：出入库单主键去重、零底层同步回调、只读对账单下拉提示与破价特批出库闭环。"""
    onto = dom.huaxia_erp

    # 1) 采购/销售出入库单主键独立命名，杜绝标签串台
    assert dom.PurchaseStockDoc.__oo_pk__ == "purchase_doc_id"
    assert dom.SalesStockDoc.__oo_pk__ == "sales_doc_id"
    sstock_create_hints = onto.infer_action_param_hints(onto.actions["SalesService.create_sales_stock_doc"])
    assert sstock_create_hints["sales_doc_id"]["description"] == "销售出入库单号"
    sstock_audit_hints = onto.infer_action_param_hints(onto.actions["SalesStockDoc.audit"])
    assert sstock_audit_hints["sales_doc_id"]["description"] == "销售出入库单号"
    pstock_audit_hints = onto.infer_action_param_hints(onto.actions["PurchaseStockDoc.audit"])
    assert pstock_audit_hints["purchase_doc_id"]["description"] == "采购出入库单号"

    # 2) 只读查询 query_partner_statement 的 partner_id 必须输出 x-oo-ref-entity: Partner
    stmt_op = onto.services["ErpQueryService"].operations["query_partner_statement"]
    stmt_prop = stmt_op.params_model.model_json_schema()["properties"]["partner_id"]
    ref_entities = [item.get("x-oo-ref-entity") for item in stmt_prop.get("anyOf", []) if isinstance(item, dict)]
    assert "Partner" in ref_entities

    # 3) 空往来单位查询被拒 + 破价特批出库纯领域闭环（零同步 Outbox 泄露）
    rt, ops, _buyer, sales, wh, fin, approver = _setup_runtime()
    try:
        with pytest.raises(InvariantError) as exc_pid:
            fin.services.invoke(dom.ErpQueryService, "query_partner_statement")
        assert exc_pid.value.code == "PARTNER_REQUIRED"

        ops.services.invoke(
            dom.MasterDataService,
            "record_stock_count",
            warehouse_id="WH-MAIN",
            product_id="PRD-A",
            available_qty=Decimal("10.00"),
            ref_unit_cost=Decimal("500.00"),
        )

        so_id = sales.services.invoke(
            dom.SalesService,
            "create_sales_order",
            customer_id="CUS-1",
            warehouse_id="WH-MAIN",
            lines=[{"product_id": "PRD-A", "qty": "2", "unit_price": "650.00"}],
        ).return_value["doc_id"]
        task_id = sales.objects(dom.SalesOrder).call(so_id, "submit").return_value
        approver.work_items.start(task_id)
        approver.work_items.complete(
            task_id,
            resolution="批准特批",
            result_payload={"approved": True, "comment": "老客户战略让利特批 650 元"},
        )
        ops.services.invoke(dom.OperationsService, "apply_approval_receipt", task_id=task_id)
        so = sales.objects(dom.SalesOrder).get(so_id)
        assert so.special_price_approved is True
        assert so.approval_comment == "老客户战略让利特批 650 元"

        sout_special = wh.services.invoke(
            dom.SalesService,
            "create_sales_stock_doc",
            sales_doc_type="sales_out",
            customer_id="CUS-1",
            warehouse_id="WH-MAIN",
            so_id=so_id,
            lines=[{"product_id": "PRD-A", "qty": "2", "unit_price": "650.00"}],
        ).return_value["doc_id"]
        audit_special = wh.objects(dom.SalesStockDoc).call(sout_special, "audit")
        assert audit_special.staged_outbox == ()
        assert wh.objects(dom.SalesStockDoc).get(sout_special).status == "audited"
    finally:
        rt.close()


def test_procurement_full_loop_approval_receive_return_payment_and_unaudit_lock() -> None:
    rt, ops, buyer, _sales, wh, fin, approver = _setup_runtime()
    try:
        # 脱敏字段校验
        sup_masked = buyer.objects(dom.Partner).get("SUP-1").to_dict()
        assert sup_masked["contact_phone"] == "***"

        # 1. 小额采购单 (< 5000) 直接审核通过，未入库前支持反审核回草稿并作废
        small_po = buyer.services.invoke(
            dom.ProcurementService,
            "create_purchase_order",
            supplier_id="SUP-1",
            warehouse_id="WH-MAIN",
            lines=[{"product_id": "PRD-A", "qty": "4", "buy_rate": "500.00"}],
            remark="小额试购",
        ).return_value
        buyer.objects(dom.PurchaseOrder).call(small_po["doc_id"], "submit")
        assert buyer.objects(dom.PurchaseOrder).get(small_po["doc_id"]).status == "approved"
        ops.objects(dom.PurchaseOrder).call(small_po["doc_id"], "unaudit")
        assert buyer.objects(dom.PurchaseOrder).get(small_po["doc_id"]).status == "draft"
        buyer.objects(dom.PurchaseOrder).call(small_po["doc_id"], "cancel", reason="合并至大额订单")
        assert buyer.objects(dom.PurchaseOrder).get(small_po["doc_id"]).status == "cancelled"

        # 2. 大额采购单 (>= 5000) -> 送审 -> 驳回 -> 修改重提 -> 审批通过
        large_po = buyer.services.invoke(
            dom.ProcurementService,
            "create_purchase_order",
            supplier_id="SUP-1",
            warehouse_id="WH-MAIN",
            lines=[{"product_id": "PRD-A", "qty": "12", "buy_rate": "500.00"}],
            deposit_amount=Decimal("1000.00"),
            remark="季度批量采购",
        ).return_value
        po_id = large_po["doc_id"]
        assert large_po["total_amount"] == "6000.00"

        task_id_1 = buyer.objects(dom.PurchaseOrder).call(po_id, "submit").return_value
        assert buyer.objects(dom.PurchaseOrder).get(po_id).status == "pending_approval"

        approver.work_items.start(task_id_1)
        approver.work_items.reject(task_id_1, reason="数量偏高，请先减至 10 台")
        applied_reject = ops.services.invoke(
            dom.OperationsService,
            "apply_approval_receipt",
            task_id=task_id_1,
        ).return_value
        assert applied_reject["status"] == "rejected"

        # 修改为正好 5000.00（边界值 >= 5000 仍须审批）并重提
        revised = buyer.services.invoke(
            dom.ProcurementService,
            "revise_purchase_order",
            po_id=po_id,
            lines=[{"product_id": "PRD-A", "qty": "10", "buy_rate": "500.00"}],
            remark="按主管意见调整为 10 台",
        ).return_value
        assert revised["status"] == "draft"
        assert revised["total_amount"] == "5000.00"

        task_id_2 = buyer.objects(dom.PurchaseOrder).call(po_id, "submit").return_value
        assert buyer.objects(dom.PurchaseOrder).get(po_id).status == "pending_approval"
        approver.work_items.start(task_id_2)
        approver.work_items.complete(
            task_id_2,
            resolution="同意采购",
            result_payload={"approved": True, "comment": "10 台备货合理，批准下单"},
        )
        applied_ok = ops.services.invoke(
            dom.OperationsService,
            "apply_approval_receipt",
            task_id=task_id_2,
        ).return_value
        assert applied_ok["status"] == "approved"

        # 3. 分批采购入库：先入 6 台（部分入库），再入 4 台（已完成）
        in1 = wh.services.invoke(
            dom.ProcurementService,
            "create_purchase_stock_doc",
            purchase_doc_type="purchase_in",
            supplier_id="SUP-1",
            warehouse_id="WH-MAIN",
            po_id=po_id,
            lines=[{"product_id": "PRD-A", "qty": "6", "buy_rate": "500.00"}],
            remark="首批到货",
        ).return_value["doc_id"]
        wh.objects(dom.PurchaseStockDoc).call(in1, "audit")
        assert buyer.objects(dom.PurchaseOrder).get(po_id).status == "partially_received"
        assert buyer.objects(dom.PurchaseOrder).get(po_id).received_qty == Decimal("6.00")
        assert wh.objects(dom.WarehouseStock).get("STK-WH-MAIN-PRD-A").available_qty == Decimal("6.00")
        assert fin.objects(dom.Partner).get("SUP-1").payable_balance == Decimal("3000.00")

        # 超量入库被拦截
        over_in = wh.services.invoke(
            dom.ProcurementService,
            "create_purchase_stock_doc",
            purchase_doc_type="purchase_in",
            supplier_id="SUP-1",
            warehouse_id="WH-MAIN",
            po_id=po_id,
            lines=[{"product_id": "PRD-A", "qty": "5", "buy_rate": "500.00"}],
        ).return_value["doc_id"]
        with pytest.raises(InvariantError) as exc_over:
            wh.objects(dom.PurchaseStockDoc).call(over_in, "audit")
        assert exc_over.value.code == "EXCEEDS_PO_QTY"
        wh.objects(dom.PurchaseStockDoc).call(over_in, "cancel", reason="录入超量作废")

        in2 = wh.services.invoke(
            dom.ProcurementService,
            "create_purchase_stock_doc",
            purchase_doc_type="purchase_in",
            supplier_id="SUP-1",
            warehouse_id="WH-MAIN",
            po_id=po_id,
            lines=[{"product_id": "PRD-A", "qty": "4", "buy_rate": "500.00"}],
            remark="尾批到货",
        ).return_value["doc_id"]
        wh.objects(dom.PurchaseStockDoc).call(in2, "audit")
        assert buyer.objects(dom.PurchaseOrder).get(po_id).status == "completed"
        assert wh.objects(dom.WarehouseStock).get("STK-WH-MAIN-PRD-A").available_qty == Decimal("10.00")
        assert fin.objects(dom.Partner).get("SUP-1").payable_balance == Decimal("5000.00")

        # 4. 采购退货（2 台，且验证超库存退货拦截）
        bad_ret = wh.services.invoke(
            dom.ProcurementService,
            "create_purchase_stock_doc",
            purchase_doc_type="purchase_return",
            supplier_id="SUP-1",
            warehouse_id="WH-MAIN",
            lines=[{"product_id": "PRD-A", "qty": "99", "buy_rate": "500.00"}],
        ).return_value["doc_id"]
        with pytest.raises(InvariantError) as exc_ret:
            wh.objects(dom.PurchaseStockDoc).call(bad_ret, "audit")
        assert exc_ret.value.code == "INSUFFICIENT_STOCK"

        ret_id = wh.services.invoke(
            dom.ProcurementService,
            "create_purchase_stock_doc",
            purchase_doc_type="purchase_return",
            supplier_id="SUP-1",
            warehouse_id="WH-MAIN",
            lines=[{"product_id": "PRD-A", "qty": "2", "buy_rate": "500.00"}],
            remark="瑕疵品退货",
        ).return_value["doc_id"]
        wh.objects(dom.PurchaseStockDoc).call(ret_id, "audit")
        assert wh.objects(dom.WarehouseStock).get("STK-WH-MAIN-PRD-A").available_qty == Decimal("8.00")
        assert fin.objects(dom.Partner).get("SUP-1").payable_balance == Decimal("4000.00")

        # 5. 供应商付款核销（校验超额核销与账户透支拦截）
        over_pay = fin.services.invoke(
            dom.FinanceService,
            "create_supplier_payment",
            supplier_id="SUP-1",
            account_id="ACC-BANK",
            amount=Decimal("2500.00"),
            related_purchase_doc_id=in2,
        ).return_value["voucher_id"]
        with pytest.raises(InvariantError) as exc_settle:
            fin.objects(dom.FinanceVoucher).call(over_pay, "audit")
        assert exc_settle.value.code == "OVER_SETTLEMENT"

        overdraft_pay = fin.services.invoke(
            dom.FinanceService,
            "create_supplier_payment",
            supplier_id="SUP-1",
            account_id="ACC-CASH",
            amount=Decimal("2500.00"),
        ).return_value["voucher_id"]
        with pytest.raises(InvariantError) as exc_bal:
            fin.objects(dom.FinanceVoucher).call(overdraft_pay, "audit")
        assert exc_bal.value.code == "INSUFFICIENT_ACCOUNT_BALANCE"

        pay_id = fin.services.invoke(
            dom.FinanceService,
            "create_supplier_payment",
            supplier_id="SUP-1",
            account_id="ACC-BANK",
            amount=Decimal("2000.00"),
            related_purchase_doc_id=in2,
            remark="核销尾批入库款",
        ).return_value["voucher_id"]
        fin.objects(dom.FinanceVoucher).call(pay_id, "audit")
        assert fin.objects(dom.SettlementAccount).get("ACC-BANK").current_balance == Decimal("8000.00")
        assert fin.objects(dom.Partner).get("SUP-1").payable_balance == Decimal("2000.00")
        assert wh.objects(dom.PurchaseStockDoc).get(in2).settled_amount == Decimal("2000.00")

        # 6. 反审核锁：已核销入库单严禁反审核
        with pytest.raises(InvariantError) as exc_lock:
            wh.objects(dom.PurchaseStockDoc).call(in2, "unaudit")
        assert exc_lock.value.code == "DOC_ALREADY_SETTLED"

        # 先反审核付款单 -> 再反审核入库单 in2 -> PO 回退至部分入库
        fin.objects(dom.FinanceVoucher).call(pay_id, "unaudit")
        assert fin.objects(dom.SettlementAccount).get("ACC-BANK").current_balance == Decimal("10000.00")
        assert fin.objects(dom.Partner).get("SUP-1").payable_balance == Decimal("4000.00")
        assert wh.objects(dom.PurchaseStockDoc).get(in2).settled_amount == Decimal("0.00")

        wh.objects(dom.PurchaseStockDoc).call(in2, "unaudit")
        assert wh.objects(dom.WarehouseStock).get("STK-WH-MAIN-PRD-A").available_qty == Decimal("4.00")
        assert fin.objects(dom.Partner).get("SUP-1").payable_balance == Decimal("2000.00")
        assert buyer.objects(dom.PurchaseOrder).get(po_id).status == "partially_received"

        # 此时仓库仅剩 4 台，若尝试反审核 6 台的 in1 将导致负库存 -> 拦截
        with pytest.raises(InvariantError) as exc_neg:
            wh.objects(dom.PurchaseStockDoc).call(in1, "unaudit")
        assert exc_neg.value.code == "UNAUDIT_NEGATIVE_STOCK"

        # 运营主管对剩余部分入库订单执行强制结单
        ops.objects(dom.PurchaseOrder).call(po_id, "force_close", reason="供应商尾货不再补发")
        assert buyer.objects(dom.PurchaseOrder).get(po_id).status == "force_closed"
    finally:
        rt.close()


def test_sales_special_price_make_to_order_shipment_return_and_receipt() -> None:
    rt, ops, buyer, sales, wh, fin, approver = _setup_runtime()
    try:
        # 1. 破价销售订单（单价 650 < 最低售价 700）必须走特批
        so_res = sales.services.invoke(
            dom.SalesService,
            "create_sales_order",
            customer_id="CUS-1",
            warehouse_id="WH-MAIN",
            lines=[{"product_id": "PRD-A", "qty": "5", "unit_price": "650.00"}],
            remark="大客户战略特价",
        ).return_value
        so_id = so_res["doc_id"]
        task_id = sales.objects(dom.SalesOrder).call(so_id, "submit").return_value
        assert sales.objects(dom.SalesOrder).get(so_id).status == "pending_approval"

        # 外部主管同意破价特批
        approver.work_items.start(task_id)
        approver.work_items.complete(
            task_id,
            resolution="同意特价",
            result_payload={"approved": True, "comment": "战略大客户首单特批 650 元"},
        )
        ops.services.invoke(dom.OperationsService, "apply_approval_receipt", task_id=task_id)
        so = sales.objects(dom.SalesOrder).get(so_id)
        assert so.status == "approved"
        assert so.special_price_approved is True

        # 未关联已特批销售单的独立破价出库必须拦截
        bad_out = wh.services.invoke(
            dom.SalesService,
            "create_sales_stock_doc",
            sales_doc_type="sales_out",
            customer_id="CUS-1",
            warehouse_id="WH-MAIN",
            lines=[{"product_id": "PRD-A", "qty": "1", "unit_price": "650.00"}],
        ).return_value["doc_id"]
        with pytest.raises(InvariantError) as exc_price:
            wh.objects(dom.SalesStockDoc).call(bad_out, "audit")
        assert exc_price.value.code == "BELOW_MIN_SALE_PRICE"

        # 2. 当前库存为 0 -> 严禁负库存出库
        out_id = wh.services.invoke(
            dom.SalesService,
            "create_sales_stock_doc",
            sales_doc_type="sales_out",
            customer_id="CUS-1",
            warehouse_id="WH-MAIN",
            so_id=so_id,
            lines=[{"product_id": "PRD-A", "qty": "5", "unit_price": "650.00"}],
            remark="按特批销售单出库",
        ).return_value["doc_id"]
        with pytest.raises(InvariantError) as exc_nostock:
            wh.objects(dom.SalesStockDoc).call(out_id, "audit")
        assert exc_nostock.value.code == "INSUFFICIENT_STOCK"

        # 3. 以销定购闭环：销售专员发起补货待办 -> 采购专员按销售单缺口生单并入库
        rep_task_id = sales.objects(dom.SalesOrder).call(so_id, "request_replenishment", note="客户急单请尽快补货").return_value
        buyer.work_items.start(rep_task_id)
        mto_po = buyer.services.invoke(
            dom.ProcurementService,
            "create_purchase_from_sales_order",
            so_id=so_id,
            supplier_id="SUP-1",
        ).return_value
        mto_po_id = mto_po["doc_id"]
        assert buyer.objects(dom.PurchaseOrder).get(mto_po_id).source_sales_order_id == so_id
        assert mto_po["total_qty"] == "5.00"
        assert mto_po["total_amount"] == "2500.00"

        buyer.objects(dom.PurchaseOrder).call(mto_po_id, "submit")
        pin_id = wh.services.invoke(
            dom.ProcurementService,
            "create_purchase_stock_doc",
            purchase_doc_type="purchase_in",
            supplier_id="SUP-1",
            warehouse_id="WH-MAIN",
            po_id=mto_po_id,
            lines=[{"product_id": "PRD-A", "qty": "5", "buy_rate": "500.00"}],
        ).return_value["doc_id"]
        wh.objects(dom.PurchaseStockDoc).call(pin_id, "audit")
        buyer.work_items.complete(rep_task_id, resolution=f"已按以销定购生成 {mto_po_id} 并完成入库")

        # 4. 现货就绪 -> 审核特批销售出库单 -> 库存归零、应收增加、销售订单完工
        wh.objects(dom.SalesStockDoc).call(out_id, "audit")
        assert wh.objects(dom.WarehouseStock).get("STK-WH-MAIN-PRD-A").available_qty == Decimal("0.00")
        assert fin.objects(dom.Partner).get("CUS-1").receivable_balance == Decimal("3250.00")
        assert sales.objects(dom.SalesOrder).get(so_id).status == "completed"

        # 5. 客户收款核销 + 反审核锁验证
        rec_id = fin.services.invoke(
            dom.FinanceService,
            "create_customer_receipt",
            customer_id="CUS-1",
            account_id="ACC-BANK",
            amount=Decimal("2000.00"),
            related_sales_doc_id=out_id,
            remark="首笔回款",
        ).return_value["voucher_id"]
        fin.objects(dom.FinanceVoucher).call(rec_id, "audit")
        assert fin.objects(dom.SettlementAccount).get("ACC-BANK").current_balance == Decimal("12000.00")
        assert fin.objects(dom.Partner).get("CUS-1").receivable_balance == Decimal("1250.00")
        assert wh.objects(dom.SalesStockDoc).get(out_id).settled_amount == Decimal("2000.00")

        # 已核销出库单禁止反审核
        with pytest.raises(InvariantError) as exc_s_lock:
            wh.objects(dom.SalesStockDoc).call(out_id, "unaudit")
        assert exc_s_lock.value.code == "DOC_ALREADY_SETTLED"

        # 客户部分销售退货（1 台按 650 元）-> 回补库存、冲减应收
        sret_id = wh.services.invoke(
            dom.SalesService,
            "create_sales_stock_doc",
            sales_doc_type="sales_return",
            customer_id="CUS-1",
            warehouse_id="WH-MAIN",
            lines=[{"product_id": "PRD-A", "qty": "1", "unit_price": "650.00"}],
            remark="客户退回1台",
        ).return_value["doc_id"]
        wh.objects(dom.SalesStockDoc).call(sret_id, "audit")
        assert wh.objects(dom.WarehouseStock).get("STK-WH-MAIN-PRD-A").available_qty == Decimal("1.00")
        assert fin.objects(dom.Partner).get("CUS-1").receivable_balance == Decimal("600.00")

        # 先反审核收款再反审核销售出库单 -> 精确回滚
        fin.objects(dom.FinanceVoucher).call(rec_id, "unaudit")
        assert fin.objects(dom.SettlementAccount).get("ACC-BANK").current_balance == Decimal("10000.00")
        wh.objects(dom.SalesStockDoc).call(out_id, "unaudit")
        assert wh.objects(dom.WarehouseStock).get("STK-WH-MAIN-PRD-A").available_qty == Decimal("6.00")
        assert sales.objects(dom.SalesOrder).get(so_id).status == "approved"
    finally:
        rt.close()


def test_warehouse_transfer_guards_and_unaudit_rollback() -> None:
    rt, ops, _buyer, _sales, wh, _fin, _approver = _setup_runtime()
    try:
        ops.services.invoke(
            dom.MasterDataService,
            "record_stock_count",
            warehouse_id="WH-MAIN",
            product_id="PRD-A",
            available_qty=Decimal("10.00"),
            ref_unit_cost=Decimal("500.00"),
        )

        # 同仓调拨拦截
        with pytest.raises(InvariantError) as exc_same:
            wh.services.invoke(
                dom.WarehouseService,
                "create_stock_transfer",
                from_warehouse_id="WH-MAIN",
                to_warehouse_id="WH-MAIN",
                product_id="PRD-A",
                qty=Decimal("3"),
            )
        assert exc_same.value.code == "SAME_WAREHOUSE_TRANSFER"

        # 缺货调拨拦截
        over_trf = wh.services.invoke(
            dom.WarehouseService,
            "create_stock_transfer",
            from_warehouse_id="WH-MAIN",
            to_warehouse_id="WH-BRANCH",
            product_id="PRD-A",
            qty=Decimal("15"),
        ).return_value["transfer_id"]
        with pytest.raises(InvariantError) as exc_short:
            wh.objects(dom.StockTransferDoc).call(over_trf, "audit")
        assert exc_short.value.code == "INSUFFICIENT_STOCK"

        # 正常调拨与反审核回滚
        trf_id = wh.services.invoke(
            dom.WarehouseService,
            "create_stock_transfer",
            from_warehouse_id="WH-MAIN",
            to_warehouse_id="WH-BRANCH",
            product_id="PRD-A",
            qty=Decimal("4"),
            remark="支援华南分仓发货",
        ).return_value["transfer_id"]
        wh.objects(dom.StockTransferDoc).call(trf_id, "audit")
        assert wh.objects(dom.WarehouseStock).get("STK-WH-MAIN-PRD-A").available_qty == Decimal("6.00")
        assert wh.objects(dom.WarehouseStock).get("STK-WH-BRANCH-PRD-A").available_qty == Decimal("4.00")

        wh.objects(dom.StockTransferDoc).call(trf_id, "unaudit")
        assert wh.objects(dom.WarehouseStock).get("STK-WH-MAIN-PRD-A").available_qty == Decimal("10.00")
        assert wh.objects(dom.WarehouseStock).get("STK-WH-BRANCH-PRD-A").available_qty == Decimal("0.00")
        assert wh.objects(dom.StockTransferDoc).get(trf_id).status == "draft"
    finally:
        rt.close()


def test_internal_account_transfer_guards_and_unaudit_rollback() -> None:
    rt, _ops, _buyer, _sales, _wh, fin, _approver = _setup_runtime()
    try:
        # 同账户转账拦截
        with pytest.raises(InvariantError) as exc_same:
            fin.services.invoke(
                dom.FinanceService,
                "create_internal_transfer",
                account_id="ACC-BANK",
                target_account_id="ACC-BANK",
                amount=Decimal("500.00"),
            )
        assert exc_same.value.code == "SAME_ACCOUNT_TRANSFER"

        # 余额不足拦截
        over_v = fin.services.invoke(
            dom.FinanceService,
            "create_internal_transfer",
            account_id="ACC-CASH",
            target_account_id="ACC-BANK",
            amount=Decimal("5000.00"),
        ).return_value["voucher_id"]
        with pytest.raises(InvariantError) as exc_bal:
            fin.objects(dom.FinanceVoucher).call(over_v, "audit")
        assert exc_bal.value.code == "INSUFFICIENT_ACCOUNT_BALANCE"

        # 正常转账与反审核回滚
        trf_v = fin.services.invoke(
            dom.FinanceService,
            "create_internal_transfer",
            account_id="ACC-BANK",
            target_account_id="ACC-CASH",
            amount=Decimal("3000.00"),
            remark="补充备用金",
        ).return_value["voucher_id"]
        fin.objects(dom.FinanceVoucher).call(trf_v, "audit")
        assert fin.objects(dom.SettlementAccount).get("ACC-BANK").current_balance == Decimal("7000.00")
        assert fin.objects(dom.SettlementAccount).get("ACC-CASH").current_balance == Decimal("5000.00")

        fin.objects(dom.FinanceVoucher).call(trf_v, "unaudit")
        assert fin.objects(dom.SettlementAccount).get("ACC-BANK").current_balance == Decimal("10000.00")
        assert fin.objects(dom.SettlementAccount).get("ACC-CASH").current_balance == Decimal("2000.00")
        assert fin.objects(dom.FinanceVoucher).get(trf_v).status == "draft"
    finally:
        rt.close()


def test_readonly_query_service_and_stock_count() -> None:
    rt, ops, _buyer, _sales, wh, fin, _approver = _setup_runtime()
    try:
        ops.services.invoke(
            dom.MasterDataService,
            "record_stock_count",
            warehouse_id="WH-MAIN",
            product_id="PRD-A",
            available_qty=Decimal("20.00"),
            ref_unit_cost=Decimal("500.00"),
        )
        out_id = wh.services.invoke(
            dom.SalesService,
            "create_sales_stock_doc",
            sales_doc_type="sales_out",
            customer_id="CUS-1",
            warehouse_id="WH-MAIN",
            lines=[{"product_id": "PRD-A", "qty": "3", "unit_price": "800.00"}],
        ).return_value["doc_id"]
        wh.objects(dom.SalesStockDoc).call(out_id, "audit")

        stock_view = ops.services.invoke(
            dom.ErpQueryService,
            "query_product_stock",
            product_id="PRD-A",
        )
        assert stock_view.total_qty == "17.00"
        assert stock_view.record_count == 1

        stmt = fin.services.invoke(
            dom.ErpQueryService,
            "query_partner_statement",
            partner_id="CUS-1",
        )
        assert stmt.receivable_balance == "2400.00"
        assert len(stmt.unsettled_docs) == 1
        assert stmt.unsettled_docs[0].unsettled_amount == "2400.00"

        overview = ops.services.invoke(dom.ErpQueryService, "get_business_overview")
        assert overview.product_count == 1
        assert overview.warehouse_count == 2
        assert overview.partner_count == 2
        assert overview.account_count == 2
        assert overview.total_cash_balance == "12000.00"
        assert overview.total_receivable == "2400.00"
    finally:
        rt.close()
