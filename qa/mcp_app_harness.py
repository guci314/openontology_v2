"""Local SEP-1865 MCP App Test Host for real-browser AI Customer Dogfooding & Visual QA.

Runs the 100% REAL ``openontology_m0`` MCP server (SQLite + OSDK + governance + real
``ui://openontology/m0-cards.html`` single-file bundle) behind a minimal Antigravity-compatible
iframe host so Playwright or an autonomous browser agent can genuinely operate the live UI
as a Chinese end-user customer and surface product/UX gaps.

Usage:
    python3.13 qa/mcp_app_harness.py --port 18765
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from openontology.mcp.m0_app import M0_APP_URI
from openontology.mcp.m0_tools import create_m0_mcp_server


def _must_ok(res: dict[str, Any], label: str) -> dict[str, Any]:
    if not res.get("ok"):
        raise RuntimeError(f"Seed step failed ({label}): {res}")
    return res["data"]


def seed_realistic_sessions(srv: Any, work_dir: Path) -> dict[str, dict[str, Any]]:
    """Open & seed two rich sandbox M0 sessions: retail_o2c (multi-table orders) + facility."""
    scenarios: dict[str, dict[str, Any]] = {}

    # ------------------------------------------------------------------
    # Scenario 1: Retail O2C (Orders + Customers + Deliveries + Invoices + Payments + Returns)
    # ------------------------------------------------------------------
    retail_db = work_dir / "retail_brain.sqlite3"
    # Seed master data and realistic orders via admin session first (then close admin session)
    admin_retail = _must_ok(
        srv.call_tool(
            "open_session",
            {
                "runtime_module": "examples.retail_o2c.runtime.retail_runtime",
                "role": "admin",
                "rls_tags": {"org": "HQ"},
                "mode": "live",
                "db_path": str(retail_db),
                "emit_cards": False,
            },
        ),
        "retail_admin_open",
    )
    aid = admin_retail["session_id"]

    customers = [
        ("CUST-101", "华润万家华东采购部", "13800138101", "VIP", "91310000101", 500000.0),
        ("CUST-102", "星辰连锁咖啡总部", "13900139102", "GOLD", "91310000102", 200000.0),
        ("CUST-103", "盒马鲜生供应链中心", "13700137103", "VIP", "91310000103", 800000.0),
        ("CUST-104", "永辉便利华南仓", "13600136104", "STANDARD", "91310000104", 120000.0),
    ]
    for cid, name, phone, level, tax_id, limit in customers:
        _must_ok(
            srv.call_tool(
                "invoke_action",
                {
                    "session_id": aid,
                    "action": "sync_customer_from_crm",
                    "params": {
                        "customer_id": cid,
                        "name": name,
                        "org": "HQ",
                        "phone": phone,
                        "level": level,
                        "tax_id": tax_id,
                        "credit_limit": limit,
                        "ai_churn_risk": 0.15,
                    },
                },
            ),
            f"seed_cust_{cid}",
        )

    _must_ok(
        srv.call_tool(
            "invoke_action",
            {
                "session_id": aid,
                "action": "open_retail_store",
                "params": {
                    "store_id": "ST-SH-01",
                    "name": "上海静安旗舰仓",
                    "org": "HQ",
                    "channel": "direct",
                    "region": "华东",
                },
            },
        ),
        "seed_store",
    )

    orders = [
        ("SO-2026-001", "CUST-101", 128000.0, True),
        ("SO-2026-002", "CUST-102", 45600.0, True),
        ("SO-2026-003", "CUST-103", 236000.0, True),
        ("SO-2026-004", "CUST-101", 68500.0, False),
        ("SO-2026-005", "CUST-104", 19200.0, False),
        ("SO-2026-006", "CUST-102", 89000.0, False),
    ]
    for oid, cid, amt, confirm in orders:
        _must_ok(
            srv.call_tool(
                "invoke_action",
                {
                    "session_id": aid,
                    "action": "create_order",
                    "params": {"order_id": oid, "customer_id": cid, "amount_total": amt, "org": "HQ"},
                },
            ),
            f"seed_order_{oid}",
        )
        if confirm:
            _must_ok(
                srv.call_tool(
                    "invoke_action",
                    {"session_id": aid, "action": "SalesOrder.confirm", "params": {"order_id": oid, "note": "常规审核确认"}},
                ),
                f"confirm_{oid}",
            )

    # Deliveries, Invoices, Payments & Allocations attached to SO-2026-001 and SO-2026-002
    _must_ok(
        srv.call_tool(
            "invoke_action",
            {"session_id": aid, "action": "create_delivery", "params": {"delivery_id": "DLV-001", "order_id": "SO-2026-001", "org": "HQ"}},
        ),
        "seed_dlv1",
    )
    _must_ok(
        srv.call_tool(
            "invoke_action",
            {"session_id": aid, "action": "create_delivery", "params": {"delivery_id": "DLV-002", "order_id": "SO-2026-001", "org": "HQ"}},
        ),
        "seed_dlv2",
    )
    _must_ok(
        srv.call_tool(
            "invoke_action",
            {"session_id": aid, "action": "complete_delivery", "params": {"delivery_id": "DLV-001"}},
        ),
        "seed_dlv1_done",
    )
    _must_ok(
        srv.call_tool(
            "invoke_action",
            {
                "session_id": aid,
                "action": "issue_invoice",
                "params": {"invoice_id": "INV-001", "order_id": "SO-2026-001", "amount": 80000.0, "due_days": 30},
            },
        ),
        "seed_inv1",
    )
    _must_ok(
        srv.call_tool(
            "invoke_action",
            {
                "session_id": aid,
                "action": "issue_invoice",
                "params": {"invoice_id": "INV-002", "order_id": "SO-2026-002", "amount": 45600.0, "due_days": 30},
            },
        ),
        "seed_inv2",
    )
    _must_ok(
        srv.call_tool(
            "invoke_action",
            {
                "session_id": aid,
                "action": "register_payment",
                "params": {
                    "payment_id": "PAY-001",
                    "customer_id": "CUST-101",
                    "amount": 80000.0,
                    "channel": "bank_transfer",
                    "order_id": "SO-2026-001",
                },
            },
        ),
        "seed_pay1",
    )
    _must_ok(
        srv.call_tool(
            "invoke_action",
            {
                "session_id": aid,
                "action": "allocate_payment",
                "params": {"allocation_id": "ALLOC-001", "payment_id": "PAY-001", "invoice_id": "INV-001", "amount": 80000.0},
            },
        ),
        "seed_alloc1",
    )
    _must_ok(
        srv.call_tool(
            "invoke_action",
            {"session_id": aid, "action": "Payment.clear", "params": {"payment_id": "PAY-001"}},
        ),
        "seed_pay1_clear",
    )
    _must_ok(
        srv.call_tool(
            "invoke_action",
            {
                "session_id": aid,
                "action": "create_return",
                "params": {"return_id": "RET-001", "order_id": "SO-2026-002", "amount": 5600.0, "reason": "外包装破损退货"},
            },
        ),
        "seed_ret1",
    )
    _must_ok(
        srv.call_tool(
            "invoke_action",
            {
                "session_id": aid,
                "action": "send_work_item",
                "params": {
                    "item_id": "WI-STORE-001",
                    "to_target": "RetailStoreManager",
                    "summary": "请复核大客户华润万家 SO-2026-004 订单折扣与排期",
                    "operation": "review_order",
                    "payload": {"order_id": "SO-2026-004", "customer": "华润万家华东采购部"},
                },
            },
        ),
        "seed_wi_store",
    )
    srv.call_tool("world_ops", {"session_id": aid, "op": "close"})

    retail_user = _must_ok(
        srv.call_tool(
            "open_session",
            {
                "runtime_module": "examples.retail_o2c.runtime.retail_runtime",
                "role": "RetailStoreManager",
                "rls_tags": {"org": "HQ"},
                "mode": "sandbox",
                "db_path": str(retail_db),
                "emit_cards": True,
            },
        ),
        "retail_user_open",
    )
    scenarios["retail"] = {
        "key": "retail",
        "label": "零售订单到回款 · 门店经理",
        "session_id": retail_user["session_id"],
    }

    # ------------------------------------------------------------------
    # Scenario 2: Facility Repair (Units + Tickets + DispatchWorkOrders)
    # ------------------------------------------------------------------
    fac_db = work_dir / "facility_brain.sqlite3"
    fac_seed = _must_ok(
        srv.call_tool(
            "open_session",
            {
                "runtime_module": "examples.facility.runtime.facility_runtime",
                "role": "DispatcherRole",
                "mode": "live",
                "db_path": str(fac_db),
                "emit_cards": False,
            },
        ),
        "facility_seed_open",
    )
    fseed_id = fac_seed["session_id"]

    units = [
        ("A-101", "A栋", "星辰咖啡", "1F", "shop"),
        ("A-102", "A栋", "极光书店", "1F", "shop"),
        ("B-201", "B栋", "云帆设计工作室", "2F", "shop"),
        ("C-305", "C栋", "中央空调制冷机房", "3F", "equipment"),
    ]
    for code, bld, tenant, flr, utype in units:
        _must_ok(
            srv.call_tool(
                "invoke_action",
                {
                    "session_id": fseed_id,
                    "action": "register_asset_unit",
                    "params": {"unit_code": code, "building": bld, "tenant_name": tenant, "floor": flr, "unit_type": utype},
                },
            ),
            f"seed_unit_{code}",
        )

    _must_ok(
        srv.call_tool(
            "invoke_action",
            {
                "session_id": fseed_id,
                "action": "create_repair_ticket",
                "params": {"ticket_id": "T-101", "unit_id": "A-101", "description": "空调室内机漏水，地面已有积水", "priority": "urgent"},
            },
        ),
        "seed_t101",
    )
    _must_ok(
        srv.call_tool(
            "invoke_action",
            {"session_id": fseed_id, "action": "RepairTicket.dispatch", "params": {"ticket_id": "T-101", "technician_name": "张伟"}},
        ),
        "seed_t101_dispatch",
    )
    _must_ok(
        srv.call_tool(
            "invoke_action",
            {
                "session_id": fseed_id,
                "action": "create_repair_ticket",
                "params": {"ticket_id": "T-102", "unit_id": "B-201", "description": "走廊射灯频闪", "priority": "normal"},
            },
        ),
        "seed_t102",
    )
    _must_ok(
        srv.call_tool(
            "invoke_action",
            {
                "session_id": fseed_id,
                "action": "create_repair_ticket",
                "params": {"ticket_id": "T-103", "unit_id": "C-305", "description": "冷却水泵异响需检修", "priority": "urgent"},
            },
        ),
        "seed_t103",
    )
    wi_t103 = _must_ok(
        srv.call_tool(
            "invoke_action",
            {"session_id": fseed_id, "action": "RepairTicket.dispatch", "params": {"ticket_id": "T-103", "technician_name": "王强"}},
        ),
        "seed_t103_dispatch",
    )["result"]["return_value"]

    fac_tech = _must_ok(
        srv.call_tool(
            "open_session",
            {
                "runtime_module": "examples.facility.runtime.facility_runtime",
                "surface": "mailbox",
                "role": "FieldTechnicianOrgan",
                "actor_id": "organ:wangqiang",
                "mode": "live",
                "db_path": str(fac_db),
                "emit_cards": False,
            },
        ),
        "facility_seed_tech_open",
    )
    ftech_id = fac_tech["session_id"]
    _must_ok(
        srv.call_tool("work_items", {"session_id": ftech_id, "op": "start", "item_id": wi_t103}),
        "seed_t103_start",
    )
    _must_ok(
        srv.call_tool(
            "work_items",
            {
                "session_id": ftech_id,
                "op": "complete",
                "item_id": wi_t103,
                "resolution": "已到机房更换水泵轴承并试运行正常",
                "result_payload": {"technician_note": "已到机房更换水泵轴承并试运行正常", "parts_replaced": "水泵轴承1套"},
            },
        ),
        "seed_t103_complete",
    )

    fac_user = _must_ok(
        srv.call_tool(
            "open_session",
            {
                "runtime_module": "examples.facility.runtime.facility_runtime",
                "role": "DispatcherRole",
                "mode": "sandbox",
                "db_path": str(fac_db),
                "emit_cards": True,
            },
        ),
        "facility_user_open",
    )
    fid = fac_user["session_id"]

    scenarios["facility"] = {
        "key": "facility",
        "label": "园区设施报修 · 物业调度员",
        "session_id": fid,
    }
    return scenarios


HOST_PAGE_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>OpenOntology M0 业务工作台（真实 MCP App 体验环境）</title>
<style>
  :root {
    --bg: #f6f8fa;
    --panel: #ffffff;
    --border: #d0d7de;
    --text: #1f2328;
    --muted: #59636e;
    --accent: #0969da;
  }
  body.dark {
    --bg: #0d1117;
    --panel: #161b22;
    --border: #30363d;
    --text: #e6edf3;
    --muted: #8b949e;
    --accent: #58a6ff;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    background: var(--bg);
    color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif;
    font-size: 13px;
  }
  .topbar {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 10px 16px;
    background: var(--panel);
    border-bottom: 1px solid var(--border);
    flex-wrap: wrap;
  }
  .brand { font-weight: 700; font-size: 14px; margin-right: 8px; }
  .tab-btn {
    border: 1px solid var(--border);
    background: transparent;
    color: var(--text);
    padding: 5px 12px;
    border-radius: 6px;
    cursor: pointer;
    font-size: 12.5px;
  }
  .tab-btn.active {
    background: rgba(9, 105, 218, 0.14);
    border-color: var(--accent);
    font-weight: 700;
  }
  .spacer { margin-left: auto; }
  .layout {
    max-width: 1120px;
    margin: 14px auto;
    padding: 0 14px 40px;
    display: flex;
    flex-direction: column;
    gap: 12px;
  }
  .card-host {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 10px;
  }
  iframe {
    width: 100%;
    min-height: 540px;
    border: none;
    display: block;
    background: transparent;
  }
  .chat-log {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 10px 12px;
  }
  .chat-log-title {
    font-size: 11.5px;
    font-weight: 700;
    color: var(--muted);
    margin-bottom: 6px;
  }
  .chat-msg {
    padding: 6px 8px;
    border-radius: 6px;
    background: rgba(9, 105, 218, 0.08);
    margin-top: 4px;
    font-size: 12px;
  }
</style>
</head>
<body>
  <div class="topbar">
    <span class="brand">OpenOntology 业务工作台</span>
    <div id="scenario-tabs"></div>
    <span class="spacer"></span>
    <button id="theme-toggle" class="tab-btn" type="button">切换深色主题</button>
  </div>
  <div class="layout">
    <div class="card-host">
      <iframe id="mcp-app-frame" src="/app.html" scrolling="no"></iframe>
    </div>
    <div class="chat-log">
      <div class="chat-log-title">卡片同步到对话的消息记录</div>
      <div id="chat-messages"><span style="color:var(--muted)">暂无同步消息</span></div>
    </div>
  </div>
<script>
const SCENARIOS = __SCENARIOS_JSON__;
let currentTheme = "light";
let currentScenarioKey = Object.keys(SCENARIOS)[0];
let appInitialized = false;
const frame = document.getElementById("mcp-app-frame");
const tabsEl = document.getElementById("scenario-tabs");
const chatEl = document.getElementById("chat-messages");
const themeBtn = document.getElementById("theme-toggle");

function hostThemeVars(theme) {
  if (theme === "dark") {
    return {
      "--color-background-primary": "#161b22",
      "--color-background-secondary": "#1f2630",
      "--color-background-tertiary": "#27303d",
      "--color-text-primary": "#e6edf3",
      "--color-text-secondary": "#8b949e",
      "--color-border-primary": "#30363d",
      "--color-border-secondary": "#262c36",
      "--color-background-info": "rgba(88,166,255,0.16)",
      "--color-border-info": "rgba(88,166,255,0.55)",
      "--color-text-info": "#79c0ff",
      "--color-background-success": "rgba(46,160,67,0.18)",
      "--color-border-success": "rgba(46,160,67,0.55)",
      "--color-text-success": "#56d364",
      "--color-background-warning": "rgba(210,153,34,0.2)",
      "--color-border-warning": "rgba(210,153,34,0.6)",
      "--color-text-warning": "#e3b341",
      "--color-background-danger": "rgba(248,81,73,0.18)",
      "--color-border-danger": "rgba(248,81,73,0.55)",
      "--color-text-danger": "#ff7b72",
    };
  }
  return {
    "--color-background-primary": "#ffffff",
    "--color-background-secondary": "#f6f8fa",
    "--color-background-tertiary": "#eef1f4",
    "--color-text-primary": "#1f2328",
    "--color-text-secondary": "#59636e",
    "--color-border-primary": "#d0d7de",
    "--color-border-secondary": "#e1e4e8",
    "--color-background-info": "rgba(9,105,218,0.1)",
    "--color-border-info": "rgba(9,105,218,0.45)",
    "--color-text-info": "#0969da",
    "--color-background-success": "rgba(26,127,55,0.12)",
    "--color-border-success": "rgba(26,127,55,0.45)",
    "--color-text-success": "#1a7f37",
    "--color-background-warning": "rgba(154,103,0,0.14)",
    "--color-border-warning": "rgba(154,103,0,0.5)",
    "--color-text-warning": "#9a6700",
    "--color-background-danger": "rgba(207,34,46,0.12)",
    "--color-border-danger": "rgba(207,34,46,0.48)",
    "--color-text-danger": "#cf222e",
  };
}

function makeHostContext() {
  return {
    theme: currentTheme,
    styles: { variables: hostThemeVars(currentTheme) },
    platform: "web",
    displayMode: "inline",
    locale: "zh-CN",
    containerDimensions: { maxHeight: 10000 },
  };
}

async function rpcCallTool(name, args) {
  const resp = await fetch("/rpc", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      jsonrpc: "2.0",
      id: Date.now(),
      method: "tools/call",
      params: { name, arguments: args || {} },
    }),
  });
  const payload = await resp.json();
  if (payload.error) throw new Error(payload.error.message || "RPC error");
  return payload.result;
}

async function loadScenario(key) {
  currentScenarioKey = key;
  renderTabs();
  const sc = SCENARIOS[key];
  if (!sc || !appInitialized) return;
  frame.contentWindow.postMessage(
    { jsonrpc: "2.0", method: "ui/notifications/tool-input", params: { arguments: { session_id: sc.session_id } } },
    "*"
  );
  const res = await rpcCallTool("open_m0_workbench", { session_id: sc.session_id });
  frame.contentWindow.postMessage(
    { jsonrpc: "2.0", method: "ui/notifications/tool-result", params: res },
    "*"
  );
}

function renderTabs() {
  tabsEl.innerHTML = "";
  for (const sc of Object.values(SCENARIOS)) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "tab-btn" + (sc.key === currentScenarioKey ? " active" : "");
    btn.textContent = sc.label;
    btn.addEventListener("click", () => loadScenario(sc.key));
    tabsEl.appendChild(btn);
  }
}

themeBtn.addEventListener("click", () => {
  currentTheme = currentTheme === "light" ? "dark" : "light";
  document.body.classList.toggle("dark", currentTheme === "dark");
  themeBtn.textContent = currentTheme === "light" ? "切换深色主题" : "切换浅色主题";
  if (appInitialized) {
    frame.contentWindow.postMessage(
      { jsonrpc: "2.0", method: "ui/notifications/host-context-changed", params: makeHostContext() },
      "*"
    );
  }
});

window.addEventListener("message", async (ev) => {
  if (ev.source !== frame.contentWindow) return;
  const msg = ev.data;
  if (!msg || msg.jsonrpc !== "2.0") return;

  if (msg.method === "ui/initialize") {
    frame.contentWindow.postMessage(
      {
        jsonrpc: "2.0",
        id: msg.id,
        result: {
          protocolVersion: (msg.params && msg.params.protocolVersion) || "2026-01-26",
          hostInfo: { name: "Antigravity-Harness", version: "1.0.0" },
          hostCapabilities: { serverTools: {}, message: {} },
          hostContext: makeHostContext(),
        },
      },
      "*"
    );
    return;
  }

  if (msg.method === "ui/notifications/initialized") {
    appInitialized = true;
    await loadScenario(currentScenarioKey);
    return;
  }

  if (msg.method === "ui/notifications/size-changed") {
    const h = msg.params && Number(msg.params.height);
    if (h && h > 200) frame.style.height = Math.min(Math.max(h + 24, 520), 6000) + "px";
    return;
  }

  if (msg.method === "tools/call") {
    try {
      const toolArgs = msg.params.arguments || {};
      if (toolArgs.session_id) {
        const matched = Object.values(SCENARIOS).find((sc) => sc.session_id === toolArgs.session_id);
        if (matched && matched.key !== currentScenarioKey) {
          currentScenarioKey = matched.key;
          renderTabs();
        }
      }
      const result = await rpcCallTool(msg.params.name, toolArgs);
      frame.contentWindow.postMessage({ jsonrpc: "2.0", id: msg.id, result }, "*");
    } catch (err) {
      frame.contentWindow.postMessage(
        { jsonrpc: "2.0", id: msg.id, error: { code: -32000, message: String(err.message || err) } },
        "*"
      );
    }
    return;
  }

  if (msg.method === "ui/message") {
    const content = (msg.params && msg.params.content) || [];
    const txt = content.map((c) => c.text || "").join(" ").trim();
    if (chatEl.textContent === "暂无同步消息") chatEl.innerHTML = "";
    const div = document.createElement("div");
    div.className = "chat-msg";
    div.textContent = txt || "(空消息)";
    chatEl.appendChild(div);
    frame.contentWindow.postMessage({ jsonrpc: "2.0", id: msg.id, result: {} }, "*");
    return;
  }

  if (msg.method === "ping") {
    frame.contentWindow.postMessage({ jsonrpc: "2.0", id: msg.id, result: {} }, "*");
  }
});

renderTabs();
</script>
</body>
</html>
"""


def open_custom_runtime_sessions(
    srv: Any,
    work_dir: Path,
    *,
    runtime_module: str,
    roles: list[str],
    rls_tags: dict[str, str],
    db_path: str | None = None,
    include_public: bool = False,
) -> dict[str, dict[str, Any]]:
    """Open live/sandbox M0 sessions for any arbitrary disposable M1 runtime module."""
    scenarios: dict[str, dict[str, Any]] = {}
    eff_db = db_path or str(work_dir / "custom_brain.sqlite3")
    for idx, role_name in enumerate(roles):
        opened = _must_ok(
            srv.call_tool(
                "open_session",
                {
                    "runtime_module": runtime_module,
                    "role": role_name,
                    "actor_id": f"human:{role_name.lower()}_01",
                    "rls_tags": rls_tags,
                    "mode": "live",
                    "db_path": eff_db,
                    "emit_cards": True,
                },
            ),
            f"open_custom_{role_name}",
        )
        key = f"role_{idx}_{role_name}"
        scenarios[key] = {
            "key": key,
            "label": f"{opened.get('ontology_name') or '自定义本体'} · {role_name}",
            "session_id": opened["session_id"],
        }
    if include_public:
        pub = _must_ok(
            srv.call_tool(
                "open_session",
                {
                    "runtime_module": runtime_module,
                    "surface": "public",
                    "actor_id": "external:portal_visitor",
                    "rls_tags": rls_tags,
                    "mode": "live",
                    "db_path": eff_db,
                    "emit_cards": True,
                },
            ),
            "open_custom_public",
        )
        scenarios["public_portal"] = {
            "key": "public_portal",
            "label": f"{pub.get('ontology_name') or '自定义本体'} · 公开服务台",
            "session_id": pub["session_id"],
        }
    return scenarios


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=18765)
    parser.add_argument("--runtime-module", type=str, default="")
    parser.add_argument("--roles", type=str, default="")
    parser.add_argument("--rls", type=str, default="{}")
    parser.add_argument("--db-path", type=str, default="")
    parser.add_argument("--public-surface", action="store_true")
    args = parser.parse_args()

    work_dir = Path(tempfile.mkdtemp(prefix="oo_qa_harness_"))
    srv = create_m0_mcp_server(allow_admin=True, session_store_path=work_dir / "sessions.json")
    lock = threading.Lock()
    if args.runtime_module:
        role_list = [r.strip() for r in args.roles.split(",") if r.strip()]
        rls_map = json.loads(args.rls or "{}")
        scenarios = open_custom_runtime_sessions(
            srv,
            work_dir,
            runtime_module=args.runtime_module,
            roles=role_list,
            rls_tags=rls_map,
            db_path=args.db_path or None,
            include_public=bool(args.public_surface),
        )
    else:
        scenarios = seed_realistic_sessions(srv, work_dir)
    host_html = HOST_PAGE_HTML.replace("__SCENARIOS_JSON__", json.dumps(scenarios, ensure_ascii=False))

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *a: Any) -> None:
            pass

        def _send(self, status: int, body: bytes, ctype: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path in ("/", "/index.html"):
                self._send(200, host_html.encode("utf-8"), "text/html; charset=utf-8")
                return
            if self.path.startswith("/app.html"):
                with lock:
                    res = srv.read_resource(M0_APP_URI)
                html = res["contents"][0]["text"]
                self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
                return
            if self.path == "/health":
                self._send(200, b'{"ok":true}', "application/json")
                return
            self._send(404, b"Not Found", "text/plain")

        def do_POST(self) -> None:
            if self.path != "/rpc":
                self._send(404, b"Not Found", "text/plain")
                return
            length = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(length)
            req = json.loads(raw.decode("utf-8"))
            with lock:
                resp = srv.handle_rpc(req)
            out = json.dumps(resp or {}, ensure_ascii=False, default=str).encode("utf-8")
            self._send(200, out, "application/json; charset=utf-8")

    httpd = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"MCP_APP_HARNESS_READY http://127.0.0.1:{args.port}/ scenarios={list(scenarios.keys())}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.session_manager.close_all()  # type: ignore[attr-defined]


if __name__ == "__main__":
    main()
