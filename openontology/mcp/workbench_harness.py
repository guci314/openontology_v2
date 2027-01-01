"""Generic M0 4-Card Local Browser Workbench Harness for Black-Box Customer Acceptance.

Auto-discovers every internal Role, external Organ Mailbox, Public Service portal, and
Sandbox session from any OpenOntology v4 ``runtime`` module, and serves the real
single-file MCP App UI (``ui://openontology/m0-cards.html``) over local HTTP.

Usage:
    python -m openontology.mcp.workbench_harness \\
        --runtime /abs/path/to/<slug>/runtime/<runtime>.py \\
        [--port 18770] [--db /abs/path/to/brain.sqlite3] [--sync] [--rls '{}']
"""

from __future__ import annotations

import argparse
import hmac
import html
import importlib
import importlib.util
import inspect
import json
import os
import secrets
import sys
import tempfile
import threading
from collections.abc import Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .m0_app import M0_APP_URI
from .m0_tools import create_m0_mcp_server

WORKBENCH_HOST_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>__WORKBENCH_TITLE__</title>
<style>
  :root {
    --bg: #f6f8fa; --panel: #ffffff; --border: #d0d7de;
    --text: #1f2328; --muted: #59636e; --accent: #0969da;
  }
  body.dark {
    --bg: #0d1117; --panel: #161b22; --border: #30363d;
    --text: #e6edf3; --muted: #8b949e; --accent: #58a6ff;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; background: var(--bg); color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif;
    font-size: 13px; overflow-x: hidden;
  }
  .topbar {
    display: flex; align-items: center; gap: 8px; padding: 8px 14px;
    background: var(--panel); border-bottom: 1px solid var(--border); flex-wrap: nowrap;
    max-width: 100%; overflow: hidden;
  }
  .brand { font-weight: 700; font-size: 13.5px; margin-right: 4px; white-space: nowrap; flex-shrink: 0; }
  #scenario-tabs { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; flex: 1 1 auto; min-width: 0; }
  .tab-btn {
    border: 1px solid var(--border); background: transparent; color: var(--text);
    padding: 4px 9px; border-radius: 6px; cursor: pointer; font-size: 12px; white-space: nowrap;
  }
  .tab-btn.active { background: rgba(9,105,218,0.14); border-color: var(--accent); font-weight: 700; }
  .spacer { display: none; }
  #theme-toggle { flex-shrink: 0; margin-left: auto; }
  @media (max-width: 1120px) { .topbar { flex-wrap: wrap; } }
  .layout { width: 100%; max-width: min(1680px, 98vw); margin: 10px auto; padding: 0 12px 32px; display: flex; flex-direction: column; gap: 10px; }
  .card-host { width: 100%; min-width: 0; background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 10px; }
  iframe { width: 100%; min-height: 540px; border: none; display: block; background: transparent; }
  details.chat-log { background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 8px 12px; }
  details.chat-log summary { display: flex; align-items: center; gap: 8px; cursor: pointer; list-style: none; font-size: 12px; font-weight: 600; color: var(--muted); user-select: none; }
  details.chat-log summary::-webkit-details-marker { display: none; }
  .chat-log-clear { margin-left: auto; border: 1px solid var(--border); background: transparent; color: var(--muted); padding: 2px 8px; border-radius: 5px; cursor: pointer; font-size: 11px; }
  .chat-log-clear:hover { color: var(--text); border-color: var(--accent); }
  .chat-msg { padding: 6px 8px; border-radius: 6px; background: rgba(9,105,218,0.08); margin-top: 6px; font-size: 12px; }
</style>
</head>
<body>
  <div class="topbar">
    <span class="brand">__WORKBENCH_TITLE__</span>
    <div id="scenario-tabs"></div>
    <span class="spacer"></span>
    <button id="theme-toggle" class="tab-btn" type="button">切换深色主题</button>
  </div>
  <div class="layout">
    <div class="card-host"><iframe id="mcp-app-frame" src="/app.html" scrolling="no"></iframe></div>
    <details class="chat-log" id="chat-log-box">
      <summary>
        <span id="chat-log-title">💬 卡片同步到对话的消息记录（0）</span>
        <button id="chat-log-clear" class="chat-log-clear" type="button">清空记录</button>
      </summary>
      <div id="chat-messages" style="margin-top:6px;"><span style="color:var(--muted)">暂无同步消息</span></div>
    </details>
  </div>
<script>
const SCENARIOS = __SCENARIOS_JSON__;
const IS_SOCIETY_ONLY = __IS_SOCIETY_ONLY_JSON__;
const CSRF_TOKEN = __CSRF_TOKEN_JSON__;
const TARGET_ORIGIN = window.location.origin;
const IS_DEBUG = /[?&]debug=1(?:&|$)/.test(window.location.search);
let currentTheme = (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches) ? "dark" : "light";
let currentScenarioKey = Object.keys(SCENARIOS)[0];
let inSocietyHome = Boolean(IS_SOCIETY_ONLY);
let activeFrameSessionId = "";
let appInitialized = false;
const SOCIETY_OR_ADMIN_OPS = new Set([
  "society_overview",
  "list_ontology_registry",
  "instantiate_world",
  "open_society_world",
  "delete_society_world",
  "counter_set_mode",
]);
const frame = document.getElementById("mcp-app-frame");
const tabsEl = document.getElementById("scenario-tabs");
const chatBox = document.getElementById("chat-log-box");
const chatTitle = document.getElementById("chat-log-title");
const chatClearBtn = document.getElementById("chat-log-clear");
const chatEl = document.getElementById("chat-messages");
const themeBtn = document.getElementById("theme-toggle");
let chatMsgCount = 0;

if (chatBox && !IS_DEBUG) {
  chatBox.style.display = "none";
}

function resetChatLog() {
  chatMsgCount = 0;
  chatEl.innerHTML = '<span style="color:var(--muted)">暂无同步消息</span>';
  if (chatTitle) chatTitle.textContent = "💬 卡片同步到对话的消息记录（0）";
  if (chatBox) chatBox.open = false;
}

if (chatClearBtn) {
  chatClearBtn.addEventListener("click", (ev) => {
    ev.preventDefault();
    ev.stopPropagation();
    resetChatLog();
  });
}

function hostThemeVars(theme) {
  if (theme === "dark") {
    return {
      "--color-background-primary": "#161b22", "--color-background-secondary": "#1f2630",
      "--color-background-tertiary": "#27303d", "--color-text-primary": "#e6edf3",
      "--color-text-secondary": "#adbac7", "--color-border-primary": "#30363d",
      "--color-border-secondary": "#262c36", "--color-background-info": "rgba(88,166,255,0.16)",
      "--color-border-info": "rgba(88,166,255,0.55)", "--color-text-info": "#79c0ff",
      "--color-background-success": "rgba(46,160,67,0.18)", "--color-border-success": "rgba(46,160,67,0.55)",
      "--color-text-success": "#56d364", "--color-background-warning": "rgba(210,153,34,0.2)",
      "--color-border-warning": "rgba(210,153,34,0.6)", "--color-text-warning": "#e3b341",
      "--color-background-danger": "rgba(248,81,73,0.18)", "--color-border-danger": "rgba(248,81,73,0.55)",
      "--color-text-danger": "#ff7b72"
    };
  }
  return {
    "--color-background-primary": "#ffffff", "--color-background-secondary": "#f6f8fa",
    "--color-background-tertiary": "#eef1f4", "--color-text-primary": "#1f2328",
    "--color-text-secondary": "#57606a", "--color-border-primary": "#d0d7de",
    "--color-border-secondary": "#e1e4e8", "--color-background-info": "rgba(9,105,218,0.1)",
    "--color-border-info": "rgba(9,105,218,0.45)", "--color-text-info": "#0969da",
    "--color-background-success": "rgba(26,127,55,0.12)", "--color-border-success": "rgba(26,127,55,0.45)",
    "--color-text-success": "#15803d", "--color-background-warning": "rgba(154,103,0,0.14)",
    "--color-border-warning": "rgba(154,103,0,0.5)", "--color-text-warning": "#854d0e",
    "--color-background-danger": "rgba(207,34,46,0.12)", "--color-border-danger": "rgba(207,34,46,0.48)",
    "--color-text-danger": "#b91c1c"
  };
}

function makeHostContext() {
  return {
    theme: currentTheme, styles: { variables: hostThemeVars(currentTheme) },
    platform: "web", displayMode: "inline", locale: "zh-CN", containerDimensions: { maxHeight: 10000 },
    hideSessionBar: false, showDebugTools: IS_DEBUG
  };
}

async function rpcCallTool(name, args) {
  const resp = await fetch("/rpc", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-OO-CSRF-Token": CSRF_TOKEN },
    body: JSON.stringify({ jsonrpc: "2.0", id: Date.now(), method: "tools/call", params: { name, arguments: args || {} } })
  });
  const payload = await resp.json();
  if (payload.error) throw new Error(payload.error.message || "RPC error");
  return payload.result;
}

async function loadSocietyHome() {
  inSocietyHome = true;
  currentScenarioKey = "";
  renderTabs();
  resetChatLog();
  if (!appInitialized) return;
  frame.contentWindow.postMessage(
    { jsonrpc: "2.0", method: "ui/notifications/tool-input", params: { arguments: { op: "society_overview" } } }, TARGET_ORIGIN
  );
  // Explicitly omit session_id so the outer demo shell bypasses any sealed mailbox/public sub-session
  const res = await rpcCallTool("world_ops", { op: "society_overview" });
  if (res && res.structuredContent && res.structuredContent.ok) {
    activeFrameSessionId = "";
  }
  frame.contentWindow.postMessage({ jsonrpc: "2.0", method: "ui/notifications/tool-result", params: res }, TARGET_ORIGIN);
}

async function loadScenario(key) {
  const changed = key !== currentScenarioKey;
  currentScenarioKey = key;
  renderTabs();
  if (changed) resetChatLog();
  if (!appInitialized) return;
  const sc = key ? SCENARIOS[key] : null;
  const openArgs = sc && sc.session_id ? { session_id: sc.session_id } : {};
  activeFrameSessionId = openArgs.session_id ? String(openArgs.session_id) : "";
  frame.contentWindow.postMessage(
    { jsonrpc: "2.0", method: "ui/notifications/tool-input", params: { arguments: openArgs } }, TARGET_ORIGIN
  );
  const res = await rpcCallTool("open_m0_workbench", openArgs);
  const nextSid = res && res.structuredContent && res.structuredContent.data && res.structuredContent.data.active_session_id;
  if (nextSid) activeFrameSessionId = String(nextSid);
  if (IS_SOCIETY_ONLY) {
    const hasCard = Boolean(res && res.structuredContent && res.structuredContent.data && res.structuredContent.data.card);
    inSocietyHome = !hasCard;
    if (!hasCard) activeFrameSessionId = "";
    renderTabs();
  }
  frame.contentWindow.postMessage({ jsonrpc: "2.0", method: "ui/notifications/tool-result", params: res }, TARGET_ORIGIN);
}

function renderTabs() {
  tabsEl.innerHTML = "";
  if (IS_SOCIETY_ONLY) {
    const homeBtn = document.createElement("button");
    homeBtn.id = "society-home-btn";
    homeBtn.type = "button";
    homeBtn.className = "tab-btn" + (inSocietyHome ? " active" : "");
    homeBtn.setAttribute("data-oo-harness-society-home", "1");
    homeBtn.textContent = "🌐 虚拟社会总控台";
    homeBtn.title = "一键返回虚拟社会总控台（即使当前停留在受限收件箱或公开服务台）";
    homeBtn.addEventListener("click", () => loadSocietyHome());
    tabsEl.appendChild(homeBtn);
  }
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
      { jsonrpc: "2.0", method: "ui/notifications/host-context-changed", params: makeHostContext() }, TARGET_ORIGIN
    );
  }
});
document.body.classList.toggle("dark", currentTheme === "dark");
themeBtn.textContent = currentTheme === "light" ? "切换深色主题" : "切换浅色主题";

window.addEventListener("message", async (ev) => {
  if (ev.source !== frame.contentWindow || ev.origin !== TARGET_ORIGIN) return;
  const msg = ev.data;
  if (!msg || msg.jsonrpc !== "2.0") return;
  if (msg.method === "ui/initialize") {
    frame.contentWindow.postMessage({
      jsonrpc: "2.0", id: msg.id,
      result: {
        protocolVersion: (msg.params && msg.params.protocolVersion) || "2026-01-26",
        hostInfo: { name: "OpenOntology-Workbench", version: "1.0.0" },
        hostCapabilities: IS_DEBUG ? { serverTools: {}, message: {} } : { serverTools: {} },
        hostContext: makeHostContext()
      }
    }, TARGET_ORIGIN);
    return;
  }
  if (msg.method === "ui/notifications/initialized") {
    appInitialized = true;
    if (IS_SOCIETY_ONLY) {
      await loadSocietyHome();
    } else {
      await loadScenario(currentScenarioKey);
    }
    return;
  }
  if (msg.method === "ui/notifications/size-changed") {
    const h = msg.params && Number(msg.params.height);
    if (h && h > 200) frame.style.height = Math.min(Math.max(h + 24, 520), 6000) + "px";
    return;
  }
  if (msg.method === "tools/call") {
    try {
      const toolArgs = { ...(msg.params.arguments || {}) };
      if (
        msg.params.name === "world_ops" &&
        SOCIETY_OR_ADMIN_OPS.has(String(toolArgs.op || "")) &&
        !toolArgs.session_id &&
        activeFrameSessionId
      ) {
        toolArgs.session_id = activeFrameSessionId;
      }
      if (toolArgs.session_id) {
        const matched = Object.values(SCENARIOS).find((sc) => sc.session_id === toolArgs.session_id);
        if (matched && matched.key !== currentScenarioKey) { currentScenarioKey = matched.key; renderTabs(); resetChatLog(); }
        else if (!matched && currentScenarioKey) { currentScenarioKey = ""; renderTabs(); resetChatLog(); }
      }
      const result = await rpcCallTool(msg.params.name, toolArgs);
      if (msg.params.name === "open_session") {
        const newSid = result && result.structuredContent && result.structuredContent.data && result.structuredContent.data.session_id;
        if (newSid) {
          const matchedNew = Object.values(SCENARIOS).find((sc) => sc.session_id === newSid);
          currentScenarioKey = matchedNew ? matchedNew.key : "";
          activeFrameSessionId = String(newSid);
          inSocietyHome = false;
          renderTabs();
          resetChatLog();
        }
      } else if (msg.params.name === "world_ops" && toolArgs.op === "open_society_world") {
        if (result && result.structuredContent && result.structuredContent.ok) {
          const openedSid = result.structuredContent.data && result.structuredContent.data.session_id;
          if (openedSid) activeFrameSessionId = String(openedSid);
          inSocietyHome = false;
          renderTabs();
          resetChatLog();
        }
      } else if (msg.params.name === "world_ops" && toolArgs.op === "reset_sandbox") {
        resetChatLog();
      }
      frame.contentWindow.postMessage({ jsonrpc: "2.0", id: msg.id, result }, TARGET_ORIGIN);
    } catch (err) {
      frame.contentWindow.postMessage(
        { jsonrpc: "2.0", id: msg.id, error: { code: -32000, message: String(err.message || err) } }, TARGET_ORIGIN
      );
    }
    return;
  }
  if (msg.method === "ui/message") {
    const content = (msg.params && msg.params.content) || [];
    const txt = content.map((c) => c.text || "").join(" ").trim();
    if (chatMsgCount === 0) chatEl.innerHTML = "";
    chatMsgCount += 1;
    const div = document.createElement("div");
    div.className = "chat-msg";
    div.textContent = txt || "(空消息)";
    chatEl.appendChild(div);
    if (chatTitle) chatTitle.textContent = `💬 卡片同步到对话的消息记录（${chatMsgCount}）`;
    if (chatBox) chatBox.open = true;
    frame.contentWindow.postMessage({ jsonrpc: "2.0", id: msg.id, result: {} }, TARGET_ORIGIN);
    return;
  }
  if (msg.method === "ping") {
    frame.contentWindow.postMessage({ jsonrpc: "2.0", id: msg.id, result: {} }, TARGET_ORIGIN);
  }
});
renderTabs();
</script>
</body>
</html>
"""


def _short_label(doc: str, fallback: str) -> str:
    text = (doc or "").strip().splitlines()[0].strip() if doc else ""
    for sep in ("：", ":", "—", "（", "("):
        if sep in text:
            text = text.split(sep, 1)[0].strip()
    return text or fallback


def _load_runtime_module(runtime_ref: str) -> Any:
    p = Path(runtime_ref)
    if p.suffix == ".py" and p.exists():
        abs_p = p.resolve()
        for anc in (abs_p.parent.parent.parent, abs_p.parent.parent):
            if str(anc) not in sys.path:
                sys.path.insert(0, str(anc))
        spec = importlib.util.spec_from_file_location(f"_oo_wb_{abs_p.stem}", str(abs_p))
        if spec is None or spec.loader is None:
            raise ImportError(f"Cannot load runtime module from {abs_p}")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    return importlib.import_module(runtime_ref)


def _discover_personas(
    runtime_ref: str,
    db_path: Path,
    adapter_dir: Path,
    *,
    run_sync: bool = False,
    rls_tags: dict[str, str] | None = None,
) -> tuple[list[tuple[str, str, dict[str, Any]]], dict[str, Any] | None, str]:
    mod = _load_runtime_module(runtime_ref)
    factory = getattr(mod, "build_runtime", None)
    if not callable(factory):
        raise RuntimeError(f"Runtime module {runtime_ref!r} does not expose build_runtime()")
    sig = inspect.signature(factory)
    kwargs: dict[str, Any] = {}
    db_url = f"sqlite:///{db_path}"
    if "db_url" in sig.parameters:
        kwargs["db_url"] = db_url
    elif "brain_db_url" in sig.parameters:
        kwargs["brain_db_url"] = db_url
    if "adapter_state_dir" in sig.parameters:
        kwargs["adapter_state_dir"] = str(adapter_dir)
    rt = factory(**kwargs)
    sync_report: dict[str, Any] | None = None
    try:
        if run_sync:
            sync_fn = getattr(mod, "sync_all_master_data", None)
            if callable(sync_fn):
                res = sync_fn(rt)
                sync_report = dict(res) if isinstance(res, dict) else {"result": res}
        onto = rt.ontology
        onto_label = _short_label(onto.description, onto.name)
        registered = [r for r in (rt.actors.list() if hasattr(rt, "actors") else ()) if getattr(r, "status", "active") == "active"]
        by_target: dict[str, list[Any]] = {}
        for rec in registered:
            if rls_tags:
                rec_rls = dict(getattr(rec, "rls_tags", None) or {})
                if any(rk in rec_rls and rec_rls[rk] != rv for rk, rv in rls_tags.items()):
                    continue
            by_target.setdefault(rec.target_name, []).append(rec)
        # Prefer human actors first when selecting the default tab representative for a role
        for recs in by_target.values():
            recs.sort(key=lambda r: (0 if getattr(r, "actor_type", "human") == "human" else 1, str(getattr(r, "display_name", "") or "")))

        specs: list[tuple[str, str, dict[str, Any]]] = []
        first_role_spec: tuple[str, str, str] | None = None
        organ_specs: list[tuple[str, str, str]] = []
        non_public_roles = [
            (rname, rspec) for rname, rspec in onto.roles.items() if not rspec.public
        ]
        # Prefer roles that already have active registered actors as primary landing & sandbox persona
        non_public_roles.sort(key=lambda item: (0 if by_target.get(item[0]) else 1))
        for rname, rspec in non_public_roles:
            r_label = _short_label(rspec.description, rname)
            actor_recs = by_target.get(rname) or []
            actor_id = actor_recs[0].actor_id if actor_recs else f"human:{rname.lower()}_01"
            who = actor_recs[0].display_name if actor_recs else r_label
            tab_label = f"{r_label} · {who}" if who != r_label else r_label
            specs.append((f"role_{rname}", tab_label, {"surface": "role", "role": rname, "actor_id": actor_id, "mode": "live"}))
            if first_role_spec is None:
                first_role_spec = (rname, tab_label, actor_id)

        for aname, aspec in onto.agent_interfaces.items():
            if aspec.trust != "organ":
                continue
            a_label = _short_label(aspec.description, aname)
            actor_recs = by_target.get(aname) or []
            actor_id = actor_recs[0].actor_id if actor_recs else f"organ:{aname.lower()}_01"
            who = actor_recs[0].display_name if actor_recs else a_label
            tab_label = f"{a_label} · {who}（收件箱）" if who != a_label else f"{a_label}（收件箱）"
            specs.append((f"mailbox_{aname}", tab_label, {"surface": "mailbox", "role": aname, "actor_id": actor_id, "mode": "live"}))
            organ_specs.append((aname, a_label if who == a_label else f"{a_label} · {who}", actor_id))

        if any(s.public for s in onto.services.values()):
            specs.append(("public_portal", "对外公开服务台", {"surface": "public", "actor_id": "external:visitor_01", "mode": "live"}))

        if first_role_spec is not None:
            rname, tab_label, actor_id = first_role_spec
            sb_role_key = f"sandbox_{rname}"
            specs.append((sb_role_key, f"{tab_label}（沙盘演练）", {"surface": "role", "role": rname, "actor_id": actor_id, "mode": "sandbox"}))
            for aname, albl, a_aid in organ_specs:
                specs.append((
                    f"sandbox_mailbox_{aname}",
                    f"{albl}（沙盘收件箱）",
                    {"surface": "mailbox", "role": aname, "actor_id": a_aid, "mode": "sandbox", "_sandbox_peer_key": sb_role_key},
                ))
        return specs, sync_report, onto_label
    finally:
        rt.close()


def build_workbench_server(
    runtime_module: str | None = None,
    *,
    port: int = 18770,
    db_path: str | Path | None = None,
    rls_tags: dict[str, str] | None = None,
    run_sync: bool = False,
    peer_runtimes: Sequence[str] = (),
    relay_db_path: str | Path | None = None,
    society_dir: str | Path | None = None,
) -> tuple[ThreadingHTTPServer, Any, dict[str, dict[str, Any]], Path, dict[str, Any] | None]:
    """Create a live local HTTP server hosting all auto-discovered M0 sessions (or an empty Virtual Society)."""
    work_dir = Path(tempfile.mkdtemp(prefix="oo_m0_workbench_"))
    eff_society_dir = Path(society_dir).resolve() if society_dir else (work_dir / "society")
    eff_society_dir.mkdir(parents=True, exist_ok=True)
    eff_db = Path(db_path).resolve() if db_path else (work_dir / "brain.sqlite3")
    eff_db.parent.mkdir(parents=True, exist_ok=True)
    adapter_dir = work_dir / "adapters"

    peers = [str(p).strip() for p in (peer_runtimes or ()) if str(p).strip()]
    multi_world = bool(peers)
    eff_relay = Path(relay_db_path).resolve() if relay_db_path else (eff_society_dir / "relay.sqlite3")
    eff_relay.parent.mkdir(parents=True, exist_ok=True)
    os.environ["OO_FEDERATION_RELAY_DB"] = str(eff_relay)
    os.environ.setdefault("OO_M0_MAX_WORKERS", "16")

    world_entries: list[tuple[str, str, Path, Path]] = []
    if runtime_module:
        world_entries.append(("", runtime_module, eff_db, adapter_dir))
    base_db_dir = eff_db.parent if db_path else work_dir
    for idx, pr in enumerate(peers, start=1):
        p_db = base_db_dir / f"peer_{idx}.sqlite3"
        p_ad = work_dir / f"adapters_peer_{idx}"
        world_entries.append((f"peer{idx}_", pr, p_db, p_ad))

    discovered: list[tuple[str, str, Path, str, list[tuple[str, str, dict[str, Any]]]]] = []
    sync_report: dict[str, Any] | None = None
    onto_labels: list[str] = []
    for key_prefix, rt_ref, w_db, w_ad in world_entries:
        p_specs, s_rep, o_label = _discover_personas(
            rt_ref, w_db, w_ad, run_sync=run_sync, rls_tags=rls_tags
        )
        if s_rep is not None and sync_report is None:
            sync_report = s_rep
        if o_label:
            onto_labels.append(o_label)
        discovered.append((key_prefix, rt_ref, w_db, o_label, p_specs))

    srv = create_m0_mcp_server(
        allow_admin=True,
        session_store_path=work_dir / "sessions.json",
        society_dir=eff_society_dir,
    )
    lock = threading.Lock()
    scenarios: dict[str, dict[str, Any]] = {}
    primary_sandbox_sid: str | None = None

    for key_prefix, rt_ref, w_db, o_label, p_specs in discovered:
        local_key_map: dict[str, str] = {}
        for raw_key, raw_label, cfg in p_specs:
            full_key = f"{key_prefix}{raw_key}"
            full_label = f"[{o_label}] {raw_label}" if (multi_world and o_label) else raw_label
            cfg_clean = dict(cfg)
            peer_key = cfg_clean.pop("_sandbox_peer_key", None)
            open_args: dict[str, Any] = {
                "runtime_module": rt_ref,
                "db_path": str(w_db),
                "emit_cards": True,
                **cfg_clean,
            }
            if cfg_clean.get("mode") == "sandbox" and multi_world:
                open_args["federated_sandbox"] = True
                if peer_key and local_key_map.get(peer_key):
                    open_args["sandbox_peer_session_id"] = local_key_map[peer_key]
                elif primary_sandbox_sid is not None:
                    open_args["sandbox_peer_session_id"] = primary_sandbox_sid
            elif peer_key and local_key_map.get(peer_key):
                open_args["sandbox_peer_session_id"] = local_key_map[peer_key]
            if rls_tags and cfg_clean.get("surface") != "public":
                open_args["rls_tags"] = dict(rls_tags)
            res = srv.call_tool("open_session", open_args)
            if not res.get("ok"):
                raise RuntimeError(f"Failed to open workbench session {full_key}: {res}")
            sid = res["data"]["session_id"]
            local_key_map[raw_key] = sid
            if cfg_clean.get("mode") == "sandbox" and primary_sandbox_sid is None:
                primary_sandbox_sid = sid
            scenarios[full_key] = {"key": full_key, "label": full_label, "session_id": sid}

    def _safe_script_json(obj: Any) -> str:
        return (
            json.dumps(obj, ensure_ascii=False)
            .replace("&", "\\u0026")
            .replace("<", "\\u003c")
            .replace(">", "\\u003e")
            .replace("\u2028", "\\u2028")
            .replace("\u2029", "\\u2029")
        )

    csrf_token = secrets.token_urlsafe(32)
    is_society_only = not bool(world_entries)
    title_prefix = " × ".join(dict.fromkeys(onto_labels)) if onto_labels else "虚拟社会"
    wb_title = f"{title_prefix} · 业务工作台"
    safe_wb_title = html.escape(wb_title, quote=True)
    host_html = (
        WORKBENCH_HOST_HTML.replace("__WORKBENCH_TITLE__", safe_wb_title)
        .replace("__SCENARIOS_JSON__", _safe_script_json(scenarios))
        .replace("__IS_SOCIETY_ONLY_JSON__", _safe_script_json(is_society_only))
        .replace("__CSRF_TOKEN_JSON__", _safe_script_json(csrf_token))
    )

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

        def _is_same_origin(self, origin: str) -> bool:
            try:
                parsed = urlparse(origin)
            except Exception:
                return False
            actual_port = self.server.server_address[1]
            return parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost") and parsed.port == actual_port

        def do_GET(self) -> None:
            if self.path in ("/", "/index.html"):
                self._send(200, host_html.encode("utf-8"), "text/html; charset=utf-8")
            elif self.path.startswith("/app.html"):
                with lock:
                    res = srv.read_resource(M0_APP_URI)
                self._send(200, res["contents"][0]["text"].encode("utf-8"), "text/html; charset=utf-8")
            elif self.path == "/health":
                self._send(200, b'{"ok":true}', "application/json")
            else:
                self._send(404, b"Not Found", "text/plain")

        def do_POST(self) -> None:
            if self.path != "/rpc":
                self._send(404, b"Not Found", "text/plain")
                return
            ctype = str(self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if ctype != "application/json":
                self._send(415, b'{"error":{"code":-32600,"message":"Content-Type must be application/json"}}', "application/json; charset=utf-8")
                return
            origin = str(self.headers.get("Origin") or "").strip()
            if origin and not self._is_same_origin(origin):
                self._send(403, b'{"error":{"code":-32003,"message":"Cross-origin /rpc request forbidden"}}', "application/json; charset=utf-8")
                return
            supplied_tok = str(self.headers.get("X-OO-CSRF-Token") or "")
            if not supplied_tok or not hmac.compare_digest(supplied_tok, csrf_token):
                self._send(403, b'{"error":{"code":-32003,"message":"Missing or invalid CSRF token"}}', "application/json; charset=utf-8")
                return
            length = int(self.headers.get("Content-Length") or "0")
            req = json.loads(self.rfile.read(length).decode("utf-8"))
            # Tag browser-originated session tool calls as ui_initiated so multi-tab clicks never hijack peer tabs
            if (
                isinstance(req, dict)
                and req.get("method") == "tools/call"
                and isinstance(req.get("params"), dict)
                and req["params"].get("name")
                in (
                    "open_session",
                    "get_role_handbook",
                    "query_objects",
                    "invoke_action",
                    "dry_run_action",
                    "work_items",
                    "call_readonly_service",
                    "world_ops",
                )
            ):
                targs = req["params"].get("arguments")
                if isinstance(targs, dict):
                    targs.setdefault("ui_initiated", True)
            with lock:
                resp = srv.handle_rpc(req)
            out = json.dumps(resp or {}, ensure_ascii=False, default=str).encode("utf-8")
            self._send(200, out, "application/json; charset=utf-8")

    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    httpd.csrf_token = csrf_token  # type: ignore[attr-defined]
    return httpd, srv, scenarios, eff_db, sync_report


def main() -> None:
    parser = argparse.ArgumentParser(description="Launch a generic OpenOntology v4 M0 4-Card browser workbench")
    parser.add_argument("--runtime", default="", help="Optional path to runtime .py file or module path (omit with --society-only)")
    parser.add_argument("--society-only", action="store_true", help="Launch directly on the Virtual Society Workbench with 0 pre-opened sessions")
    parser.add_argument("--society-dir", default="", help="Optional persistent Virtual Society directory")
    parser.add_argument("--peer-runtime", action="append", default=[], help="Optional peer runtime(s) to mount in the same federated workbench")
    parser.add_argument("--relay-db", default="", help="Optional shared federation relay SQLite path")
    parser.add_argument("--port", type=int, default=18770, help="Local TCP port (default: 18770)")
    parser.add_argument("--db", default="", help="Optional SQLite DB path (defaults to an isolated temp DB)")
    parser.add_argument("--sync", action="store_true", help="Invoke sync_all_master_data(rt) if defined on runtime")
    parser.add_argument("--rls", default="{}", help="Optional JSON dict of RLS tags applied to opened sessions")
    args = parser.parse_args()
    if not args.runtime and not args.society_only:
        parser.error("either --runtime or --society-only is required")

    rls_map = json.loads(args.rls or "{}")
    httpd, srv, scenarios, eff_db, sync_rep = build_workbench_server(
        args.runtime or None,
        port=args.port,
        db_path=args.db or None,
        rls_tags=rls_map or None,
        run_sync=bool(args.sync),
        peer_runtimes=args.peer_runtime,
        relay_db_path=args.relay_db or None,
        society_dir=args.society_dir or None,
    )
    actual_port = httpd.server_address[1]
    labels = [sc["label"] for sc in scenarios.values()]
    print(
        f"OO_M0_WORKBENCH_READY http://127.0.0.1:{actual_port}/ personas={labels} sync={sync_rep} db={eff_db}",
        flush=True,
    )
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        srv.session_manager.close_all()  # type: ignore[attr-defined]


if __name__ == "__main__":
    main()
