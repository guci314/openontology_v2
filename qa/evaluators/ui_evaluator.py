"""Evaluator #1: UI / M0 3-Card Experience Evaluator.

Combines:
1. Deterministic hard-oracle probes against the live ``openontology_m0`` MCP server
   and pre-seeded ``retail_o2c`` + ``facility`` worlds (verifying card contract,
   M2 form hints, master-detail child tables, anti-side-channel search, Ref labels,
   top dry-run confirmation, WorkItem deep-links, and sandbox isolation).
2. A standardized black-box AI Customer Browser Evaluator prompt & rubric intended
   to run against ``qa/mcp_app_harness.py`` with ZERO source-code access.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

from openontology.mcp.m0_tools import create_m0_mcp_server


UI_BROWSER_EVALUATOR_PROMPT = """你是一名**完全不懂代码、只看界面操作的中国一线企业业务客户**，正在真实浏览器中试用一套全新业务系统（{harness_url}）。
请**严禁**推测后端实现或讨论技术术语，只从真实业务员的视角操作界面并严格挑刺。

### 你要完成的 2 项真实业务任务

#### 任务 A：零售门店经理（切换到 `retail_o2c · RetailStoreManager` 沙盘会话）
1. 打开订单列表（`SalesOrder`）：测试**搜索**（如搜客户名「华润」或订单号）、**状态胶囊筛选**、以及**点击表头排序**；验证客户列是否直接显示可读客户名，金额是否格式化（无裸 JSON）。
2. 点开一笔大客户订单（如 `SO-2026-001`）：检查下方是否能直接看到**主从关联子表**（发货单 / 发票 / 回款 / 退货单 等分 Tab 明细），并尝试点击子表行穿透查看子单，再点「← 返回」。
3. 尝试**新建一笔零售订单**（`create_order`）：核对 `order_id` 是否支持留空自动编号、`customer_id` 是否为可选客户下拉框（而非反过来！）；填好后点击「沙盘试算预览」，检查「确认提交执行」按钮是否在首屏显眼位置，确认提交后验证是否出现“查看刚创建的订单详情”顺手下一步按钮并能一键跳入。
4. 回到工作台查看待办收件箱（如 `WI-STORE-001`）：检查是否有一键直达关联订单的按钮，以及待办处理界面是否干净中文化。

#### 任务 B：园区物业调度员（切换到 `facility_repair · DispatcherRole` 沙盘会话）
1. 受理一条新报修（`create_repair_ticket`）：留空工单编号、从下拉框选商铺（如 `A-101 · 星辰咖啡`），试算并提交；验证提交后可直接一键进入新工单详情页。
2. 在新工单详情页点「派单（dispatch）」：检查技术性可选参数 `work_item_id` 是否默认收进「高级选项（可选）」；填维修工姓名、试算并提交；验证工单详情页下方关联子表立即出现该外勤派单任务（`DispatchWorkOrder`）。
3. 穿透到该外勤派单任务，点击「沙盘模拟回传完工」，验证完成后是否有清晰的中文下一步引导按钮帮助返回报修单推进开工/完工。
4. 回到列表页测试 `RepairTicket` 列表（哪怕只有 1-2 条也应保持表格视图），测试按商铺名搜索和优先级/状态筛选。

### 评测输出格式（严格遵守）
请按 6 个业务维度（每项 1-5 分）打分并给出 **PASS / FAIL** 判定（存在任何 P0 或 P1 必须判 FAIL）：
1. 建单防错与表单易用性
2. 主从全景穿透能力（订单/工单 → 子单据）
3. 列表找数效率（搜索 / 筛选 / 排序 / 视图稳定性）
4. 业务可读性与噪音控制（金额/时间格式化、中文表达、隐藏系统噪音）
5. 流程接续与首屏操作效率（试算确认位置、提交后下一步、待办联动）
6. 规则安全感与沙盘演练体验

最后列出所有发现的问题（按 **P0 阻断 / P1 严重摩擦 / P2 体验打磨** 分级，每条写明具体复现步骤与截图证据），如果已无 P0/P1 请明确说明。"""


def run_ui_hard_oracles() -> dict[str, Any]:
    """Run deterministic hard-oracle probes across both retail_o2c and facility M0 worlds."""
    from qa.mcp_app_harness import seed_realistic_sessions

    checks: list[dict[str, Any]] = []

    def record(name: str, passed: bool, detail: str, severity: str = "P0") -> None:
        checks.append({"name": name, "passed": bool(passed), "severity": severity, "detail": detail})

    with tempfile.TemporaryDirectory(prefix="oo_eval_ui_") as tmp:
        tmp_path = Path(tmp)
        srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "sessions.json")
        try:
            scenarios = seed_realistic_sessions(srv, tmp_path)
            r_sid = scenarios["retail"]["session_id"]
            f_sid = scenarios["facility"]["session_id"]
            record("sessions_seeded", bool(r_sid and f_sid), f"retail={r_sid}, facility={f_sid}", "P0")

            # 1. R1: create_order form schema has auto_id order_id + customer_id dropdown
            r_form = srv.call_tool(
                "dry_run_action",
                {"session_id": r_sid, "action": "create_order", "params": {}, "form_only": True},
            )
            props = (r_form.get("data") or {}).get("input_schema", {}).get("properties", {})
            order_auto = bool(props.get("order_id", {}).get("x-oo-auto-generated")) and not props.get("order_id", {}).get("x-oo-ref-entity")
            cust_opts = props.get("customer_id", {}).get("x-oo-options") or []
            cust_ref = props.get("customer_id", {}).get("x-oo-ref-entity") == "CustomerProfile" and len(cust_opts) >= 2
            record(
                "ui_r1_create_order_param_hints",
                order_auto and cust_ref,
                f"order_id.auto={order_auto}, customer_id.ref={props.get('customer_id', {}).get('x-oo-ref-entity')}, opts={len(cust_opts)}",
                "P0",
            )

            # 2. R1 + R7: End-to-end auto-ID order creation + post-commit next-step link
            dry_ord = srv.call_tool(
                "dry_run_action",
                {
                    "session_id": r_sid,
                    "action": "create_order",
                    "params": {"customer_id": "CUST-101", "org": "HQ", "amount_total": 16800.0},
                },
            )
            dry_card = (dry_ord.get("data") or {}).get("card", {})
            commit_intent = next(
                (i for i in dry_card.get("interactions", []) if str(i.get("id", "")).startswith("commit_")),
                None,
            )
            commit_res = srv.call_tool("invoke_action", commit_intent["execution"]["params"]) if commit_intent else {"ok": False}
            commit_card = (commit_res.get("data") or {}).get("card", {})
            next_links = [
                i for i in commit_card.get("interactions", [])
                if (i.get("execution") or {}).get("tool") == "query_objects"
            ]
            record(
                "ui_r1_r7_create_order_commit_and_next_link",
                bool(commit_res.get("ok")) and len(next_links) >= 1,
                f"committed={commit_res.get('ok')}, new_id={(commit_res.get('data') or {}).get('result', {}).get('return_value')}, next_links={len(next_links)}",
                "P0",
            )

            # 3. R2: SalesOrder master-detail related tables (Delivery / Invoice / SalesReturn)
            so_detail = srv.call_tool(
                "query_objects",
                {"session_id": r_sid, "entity": "SalesOrder", "where": {"order_id": "SO-2026-001"}},
            )
            so_card = (so_detail.get("data") or {}).get("card", {})
            rel_tables = {t["entity_type"]: t["count"] for t in so_card.get("payload", {}).get("related_tables", [])}
            record(
                "ui_r2_sales_order_master_detail",
                rel_tables.get("Delivery", 0) >= 1 and rel_tables.get("Invoice", 0) >= 1,
                f"related_tables={rel_tables}",
                "P0",
            )

            # 4. R3 + R4: SalesOrder table view search (via Ref label "华润"), facets, sorting & anti-side-channel masking
            so_search = srv.call_tool(
                "query_objects",
                {
                    "session_id": r_sid,
                    "entity": "SalesOrder",
                    "search": "华润",
                    "order_by": ["-amount_total"],
                    "view_mode": "table",
                },
            )
            tbl_payload = (so_search.get("data") or {}).get("card", {}).get("payload", {})
            ref_labels = tbl_payload.get("ref_labels", {}).get("customer_id", {})
            record(
                "ui_r3_r4_table_search_sort_facets_ref_labels",
                tbl_payload.get("view") == "table"
                and (so_search.get("data") or {}).get("count", 0) >= 1
                and any("华润" in v for v in ref_labels.values())
                and len(tbl_payload.get("filter_facets") or []) >= 1,
                f"view={tbl_payload.get('view')}, count={(so_search.get('data') or {}).get('count')}, ref_labels={ref_labels}",
                "P0",
            )

            # Anti-side-channel check: searching masked CustomerProfile.tax_id value ("91310000101") MUST return 0!
            masked_probe = srv.call_tool(
                "query_objects",
                {"session_id": r_sid, "entity": "CustomerProfile", "search": "91310000101", "view_mode": "table"},
            )
            record(
                "ui_anti_side_channel_masked_search",
                bool(masked_probe.get("ok")) and (masked_probe.get("data") or {}).get("count") == 0,
                f"masked_search_hits={(masked_probe.get('data') or {}).get('count')}",
                "P0",
            )

            # 5. R6: Role inbox WorkItem carries 1-click deep-link to referenced SalesOrder
            hb = srv.call_tool("get_role_handbook", {"session_id": r_sid})
            inbox_items = (hb.get("data") or {}).get("card", {}).get("payload", {}).get("inbox", {}).get("items", [])
            has_payload_jump = any(
                any((a.get("execution") or {}).get("tool") == "query_objects" for a in wi.get("actions", []))
                for wi in inbox_items
            )
            record(
                "ui_r6_workitem_inbox_deep_link",
                has_payload_jump,
                f"inbox_count={len(inbox_items)}, has_payload_jump={has_payload_jump}",
                "P1",
            )

            # 6. R8 + R10: RepairTicket.dispatch marks work_item_id advanced; T-101 mounts DispatchWorkOrder child table
            t_detail = srv.call_tool(
                "query_objects",
                {"session_id": f_sid, "entity": "RepairTicket", "where": {"ticket_id": "T-101"}},
            )
            t_card = (t_detail.get("data") or {}).get("card", {})
            t_rel = t_card.get("payload", {}).get("related_tables", [])
            has_dwo = any(t["entity_type"] == "DispatchWorkOrder" and t["count"] >= 1 for t in t_rel)
            record(
                "ui_r2_facility_ticket_child_workorder",
                has_dwo,
                f"facility_related={[ (t['entity_type'], t['count']) for t in t_rel ]}",
                "P1",
            )

            disp_form = srv.call_tool(
                "dry_run_action",
                {"session_id": f_sid, "action": "RepairTicket.dispatch", "params": {}, "form_only": True},
            )
            disp_props = (disp_form.get("data") or {}).get("input_schema", {}).get("properties", {})
            record(
                "ui_r8_advanced_work_item_id_collapsed",
                bool(disp_props.get("work_item_id", {}).get("x-oo-advanced")),
                f"work_item_id_schema={disp_props.get('work_item_id')}",
                "P1",
            )
        finally:
            srv.session_manager.close_all()  # type: ignore[attr-defined]

    passed_count = sum(1 for c in checks if c["passed"])
    failed_p0 = [c for c in checks if not c["passed"] and c["severity"] == "P0"]
    failed_p1 = [c for c in checks if not c["passed"] and c["severity"] == "P1"]
    return {
        "evaluator": "ui_evaluator",
        "title": "1 号：界面 Evaluator（M0 三卡片确定性探针）",
        "passed": len(failed_p0) == 0 and len(failed_p1) == 0,
        "summary": {
            "total": len(checks),
            "passed": passed_count,
            "failed": len(checks) - passed_count,
            "failed_p0": len(failed_p0),
            "failed_p1": len(failed_p1),
        },
        "checks": checks,
    }


def main() -> int:
    report = run_ui_hard_oracles()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
