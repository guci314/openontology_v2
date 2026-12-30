/**
 * dsh-openontology-m0 浏览器半源码（构建产物为 lib/client.js，通过 DSH __ModuleLoader__ 加载）。
 *
 * 1. 直接复用 plugins/antigravity-openontology/ui/src/renderer.js 与 styles.css，实现双端同源四卡片体验；
 * 2. 注册 DSH 原生右侧边栏 Tab（`sidebarRightTabs` + `sidebar.right.pane.tab`），通过
 *    `/api/oo-m0/call-tool` 毫秒级直调 `oo-m0` MCP，并通过 `/api/oo-m0/focus-context` 与
 *    `get_workbench_focus` 实现双向焦点同步与脏表单保护；
 * 3. 保留对话流内 `oo-card` 代码块的优雅渲染，并提供「在右侧工作台打开」一键联动。
 */

import { CARD_SCHEMA, createM0CardController } from "../../antigravity-openontology/ui/src/renderer.js";

export const VERSION = "0.2.0";
export const name = "openontology-m0-cards";
export const WORKBENCH_TAB_ID = "dsh-openontology-m0-workbench";
export const WORKBENCH_TAB_KIND = "openontology-workbench";

const WRAP_CLASS = "dsh-oo-card-wrap";
export const processed = new Map();
let styleEl = null;

// __OO_SHARED_CSS__ is replaced at build time by build.mjs with Antigravity styles.css + DSH adapter overrides.
const SHARED_CSS = "__OO_SHARED_CSS__";

const DSH_EXTRA_CSS = `
.${WRAP_CLASS} { margin: 10px 0; scroll-margin-bottom: 120px; }
.oo-dsh-sidebar-root {
  width: 100%; max-width: 100%; min-width: 0; height: 100%; min-height: 0;
  container-type: inline-size; box-sizing: border-box; display: flex; flex-direction: column;
  overflow-y: auto; overflow-x: hidden; padding: 8px 10px 24px;
  --color-background-primary: var(--dsw-alias-bg-base, transparent);
  --color-background-secondary: var(--dsw-alias-bg-subtle, rgba(128, 128, 128, 0.08));
  --color-text-primary: var(--dsw-alias-label-primary, inherit);
  --color-text-secondary: var(--dsw-alias-label-secondary, #57606a);
  --color-border-primary: var(--dsw-alias-border-primary, rgba(128, 128, 128, 0.35));
  --color-border-secondary: var(--dsw-alias-border-secondary, rgba(128, 128, 128, 0.24));
  --color-text-info: var(--dsw-alias-brand-primary, #0969da);
  --color-border-info: var(--dsw-alias-brand-border, rgba(9, 105, 218, 0.45));
  --color-background-info: var(--dsw-alias-brand-bg, rgba(9, 105, 218, 0.1));
  --color-text-danger: var(--dsw-alias-danger-text, #b91c1c);
  --color-border-danger: var(--dsw-alias-danger-border, rgba(185, 28, 28, 0.5));
  --color-background-danger: var(--dsw-alias-danger-bg, rgba(220, 38, 38, 0.12));
  --color-text-warning: var(--dsw-alias-warning-text, #854d0e);
  --color-border-warning: var(--dsw-alias-warning-border, rgba(180, 83, 9, 0.5));
  --color-background-warning: var(--dsw-alias-warning-bg, rgba(217, 119, 6, 0.14));
  --color-text-success: var(--dsw-alias-success-text, #15803d);
  --color-border-success: var(--dsw-alias-success-border, rgba(21, 128, 61, 0.5));
  --color-background-success: var(--dsw-alias-success-bg, rgba(22, 163, 74, 0.14));
  color: var(--dsw-alias-label-primary, var(--color-text-primary, inherit));
  background: var(--dsw-alias-bg-base, var(--color-background-primary, transparent));
}
body.dark .oo-dsh-sidebar-root,
.dark .oo-dsh-sidebar-root,
.dsh-dark .oo-dsh-sidebar-root,
[data-theme="dark"] .oo-dsh-sidebar-root {
  --color-background-primary: var(--dsw-alias-bg-base, #0d1117);
  --color-background-secondary: var(--dsw-alias-bg-subtle, #161b22);
  --color-text-secondary: var(--dsw-alias-label-secondary, #adbac7);
  --color-text-info: var(--dsw-alias-brand-primary, #79c0ff);
  --color-border-info: var(--dsw-alias-brand-border, rgba(88, 166, 255, 0.5));
  --color-background-info: var(--dsw-alias-brand-bg, rgba(88, 166, 255, 0.16));
  --color-text-danger: var(--dsw-alias-danger-text, #ff7b72);
  --color-border-danger: var(--dsw-alias-danger-border, rgba(255, 123, 114, 0.55));
  --color-background-danger: var(--dsw-alias-danger-bg, rgba(248, 81, 73, 0.18));
  --color-text-warning: var(--dsw-alias-warning-text, #e3b341);
  --color-border-warning: var(--dsw-alias-warning-border, rgba(227, 179, 65, 0.55));
  --color-background-warning: var(--dsw-alias-warning-bg, rgba(210, 153, 34, 0.2));
  --color-text-success: var(--dsw-alias-success-text, #56d364);
  --color-border-success: var(--dsw-alias-success-border, rgba(86, 211, 100, 0.55));
  --color-background-success: var(--dsw-alias-success-bg, rgba(46, 160, 67, 0.18));
}
@media (prefers-color-scheme: dark) {
  body:not(.light):not([data-theme="light"]) .oo-dsh-sidebar-root {
    --color-text-secondary: var(--dsw-alias-label-secondary, #adbac7);
    --color-text-info: var(--dsw-alias-brand-primary, #79c0ff);
    --color-text-danger: var(--dsw-alias-danger-text, #ff7b72);
    --color-border-danger: var(--dsw-alias-danger-border, rgba(255, 123, 114, 0.55));
    --color-background-danger: var(--dsw-alias-danger-bg, rgba(248, 81, 73, 0.18));
    --color-text-warning: var(--dsw-alias-warning-text, #e3b341);
    --color-border-warning: var(--dsw-alias-warning-border, rgba(227, 179, 65, 0.55));
    --color-background-warning: var(--dsw-alias-warning-bg, rgba(210, 153, 34, 0.2));
    --color-text-success: var(--dsw-alias-success-text, #56d364);
  }
}
.oo-dsh-sidebar-root * { box-sizing: border-box; }
.oo-dsh-sidebar-root .oo-shell,
.oo-dsh-sidebar-root .oo-card-wrap,
.oo-dsh-sidebar-root .oo-body { width: 100%; max-width: 100%; min-width: 0; }
.oo-dsh-sidebar-root .oo-head { flex-wrap: wrap; }
.oo-dsh-sidebar-root .oo-title { min-width: 0; word-break: break-word; }
.oo-dsh-inline-bar {
  display: flex; align-items: center; justify-content: flex-end; gap: 6px;
  padding: 5px 10px; border-top: 1px solid var(--color-border-secondary, rgba(128,128,128,.2));
  background: var(--color-background-secondary, rgba(128,128,128,.04));
}
`;

export function ensureStyles(doc = document) {
  if (styleEl && styleEl.isConnected) return;
  const style = doc.createElement("style");
  style.setAttribute("data-plugin", "dsh-openontology-m0");
  style.textContent = `${SHARED_CSS}\n${DSH_EXTRA_CSS}`;
  if (doc.head) doc.head.appendChild(style);
  styleEl = style;
}

export function submitPromptToDshComposer(text) {
  const prompt = String(text || "").trim();
  if (!prompt || typeof document === "undefined") return false;
  const rich =
    document.querySelector('[data-composer-input][contenteditable="true"]') ||
    document.querySelector('[data-composer-input]') ||
    document.querySelector('[contenteditable="true"][role="textbox"]');
  if (rich) {
    try {
      if (typeof rich.focus === "function") rich.focus();
      if (typeof ClipboardEvent === "function" && typeof DataTransfer === "function") {
        const dt = new DataTransfer();
        dt.setData("text/plain", prompt);
        rich.dispatchEvent(new ClipboardEvent("paste", { bubbles: true, cancelable: true, clipboardData: dt }));
      } else {
        rich.textContent = prompt;
        rich.dispatchEvent(new Event("input", { bubbles: true }));
      }
      if (typeof KeyboardEvent === "function") {
        rich.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", code: "Enter", bubbles: true, cancelable: true }));
      }
      return true;
    } catch {
      // fall through to textarea fallback
    }
  }
  const ta = document.querySelector("textarea");
  if (ta) {
    ta.value = prompt;
    ta.dispatchEvent(new Event("input", { bubbles: true }));
    if (typeof ta.focus === "function") ta.focus();
    return true;
  }
  return false;
}

export function createDshBridge({ fetchImpl, sendMessageImpl, allowFocusSync = false, clientId = null } = {}) {
  const doFetch = fetchImpl || (typeof fetch === "function" ? fetch.bind(globalThis) : null);
  const doSend = sendMessageImpl || submitPromptToDshComposer;
  const effClientId = String(clientId || `oo_tab_${Math.random().toString(36).slice(2, 10)}`);
  let cachedToken = "";

  async function ensureToken() {
    if (cachedToken || !doFetch) return cachedToken;
    try {
      const hResp = await doFetch("/api/oo-m0/health", { method: "GET" });
      if (hResp && hResp.ok) {
        const hData = await hResp.json();
        if (hData && typeof hData.bridgeToken === "string") {
          cachedToken = hData.bridgeToken;
        }
      }
    } catch {
      // Ignore health probe failures in offline/mocked tests
    }
    return cachedToken;
  }

  return {
    clientId: effClientId,
    async callServerTool({ name: toolName, arguments: args }) {
      if (!doFetch) throw new Error("当前环境不支持直接调用后端工具");
      const token = await ensureToken();
      const headers = { "Content-Type": "application/json" };
      if (token) headers["X-OO-M0-Token"] = token;
      const resp = await doFetch("/api/oo-m0/call-tool", {
        method: "POST",
        headers,
        body: JSON.stringify({ name: toolName, arguments: args || {} }),
      });
      const data = await resp.json();
      if (!resp.ok || data.ok === false) {
        return {
          isError: true,
          content: [{ type: "text", text: JSON.stringify({ ok: false, error: data.error || "BRIDGE_ERROR", message: data.message || `HTTP ${resp.status}` }) }],
        };
      }
      return data.result;
    },
    canSendMessage: () => true,
    sendMessage: (text) => {
      doSend(text);
      return Promise.resolve({});
    },
    async updateModelContext(text) {
      // Only the active right-sidebar workbench controller may report Right -> Left focus context
      if (!allowFocusSync || !doFetch) return;
      try {
        const token = await ensureToken();
        const headers = { "Content-Type": "application/json" };
        if (token) headers["X-OO-M0-Token"] = token;
        await doFetch("/api/oo-m0/focus-context", {
          method: "POST",
          headers,
          body: JSON.stringify({ text: String(text || ""), clientId: effClientId }),
        });
      } catch {
        // Best-effort silent Right -> Left context sync
      }
    },
  };
}

function parseCardFromPre(pre) {
  const code = (pre && pre.querySelector ? pre.querySelector("code") : null) || pre;
  const raw = String((code && code.textContent) || "").trim();
  if (!raw || !raw.startsWith("{") || !raw.includes(CARD_SCHEMA)) return null;
  try {
    const obj = JSON.parse(raw);
    if (obj && obj.schema === CARD_SCHEMA && obj.card_type) return { raw, card: obj };
  } catch {
    return null;
  }
  return null;
}

export function renderCardElement(card, { doc = document, bridge = null, onOpenSidebar = null } = {}) {
  ensureStyles(doc);
  const wrap = doc.createElement("div");
  wrap.className = WRAP_CLASS;
  const host = doc.createElement("div");
  wrap.appendChild(host);
  const effBridge = bridge || createDshBridge({ allowFocusSync: false });
  const controller = createM0CardController({ root: host, doc, bridge: effBridge });
  controller.applyToolResult({ structuredContent: { ok: true, data: { card } } });
  if (typeof onOpenSidebar === "function") {
    const foot = doc.createElement("div");
    foot.className = "oo-dsh-inline-bar";
    const openBtn = doc.createElement("button");
    openBtn.type = "button";
    openBtn.className = "oo-btn oo-btn-primary";
    openBtn.textContent = "📌 在右侧工作台打开";
    openBtn.addEventListener("click", () => onOpenSidebar(card));
    foot.appendChild(openBtn);
    wrap.appendChild(foot);
  }
  wrap._ooController = controller;
  return wrap;
}

export function processBlock(pre, parsed, opts = {}) {
  const parent = pre && pre.parentNode;
  if (!parent) return;
  const cardEl = renderCardElement(parsed.card, opts);
  const prevDisplay = pre.style ? pre.style.display : "";
  if (pre.style) pre.style.display = "none";
  parent.insertBefore(cardEl, pre);
  processed.set(pre, {
    raw: parsed.raw,
    el: cardEl,
    cleanup() {
      if (cardEl.parentNode) cardEl.remove();
      if (pre.style) pre.style.display = prevDisplay;
      processed.delete(pre);
    },
  });
}

function registerRightSidebar(ctx, hostRequire) {
  if (!ctx || typeof ctx.inject !== "function") return () => {};
  let React = null;
  try {
    React = typeof hostRequire === "function" ? hostRequire("react") : null;
  } catch {
    React = null;
  }
  if (!React || typeof React.createElement !== "function") return () => {};

  const h = React.createElement;
  const bridge = createDshBridge({ allowFocusSync: true });
  let activeSidebarRight = null;
  let activeWorkbenchCtrl = null;
  let pendingSidebarCard = null;

  function WorkbenchTabTitle() {
    return h("span", { style: { display: "inline-flex", alignItems: "center", gap: "5px" } }, "🧩 业务工作台");
  }

  function WorkbenchTabBody() {
    const mountRef = React.useRef(null);
    React.useEffect(() => {
      const el = mountRef.current;
      if (!el) return undefined;
      ensureStyles(document);
      const ctrl = createM0CardController({ root: el, doc: document, bridge });
      activeWorkbenchCtrl = ctrl;
      ctrl.render();
      if (pendingSidebarCard) {
        const toOpen = pendingSidebarCard;
        pendingSidebarCard = null;
        ctrl.applyToolResult({ structuredContent: { ok: true, data: { card: toOpen } } });
      } else {
        bridge
          .callServerTool({ name: "open_m0_workbench", arguments: {} })
          .then((res) => ctrl.applyToolResult(res))
          .catch(() => {});
      }
      ctrl.startFocusPolling(window, document, 2500);
      return () => {
        if (activeWorkbenchCtrl === ctrl) activeWorkbenchCtrl = null;
        ctrl.stopFocusPolling();
      };
    }, []);
    return h("div", { ref: mountRef, className: "oo-dsh-sidebar-root" });
  }

  ctx.inject(["sidebarRight", "sidebarRightTabs", "slots"], (scope) => {
    try {
      activeSidebarRight = scope.sidebarRight || null;
      if (scope.sidebarRightTabs && typeof scope.sidebarRightTabs.register === "function") {
        scope.effect(
          () =>
            scope.sidebarRightTabs.register({
              id: WORKBENCH_TAB_ID,
              kind: WORKBENCH_TAB_KIND,
              multiple: false,
              keepMounted: true,
              priority: "extension",
              title: () => "业务工作台",
              guide: [
                {
                  id: "open",
                  order: 35,
                  title: () => "企业业务工作台",
                  description: () => "可视化业务单据、台账与审批工作台（与左侧对话实时联动）",
                },
              ],
            }),
          "dsh-openontology-m0.sidebar-type"
        );
      }
      if (scope.slots && typeof scope.slots.inject === "function") {
        scope.effect(
          () =>
            scope.slots.inject("sidebar.right.pane.tab", () =>
              scope.slots.register({ name: "sidebar.right.pane.tab", key: WORKBENCH_TAB_ID }, WorkbenchTabBody)
            ),
          "dsh-openontology-m0.sidebar-body"
        );
        scope.effect(
          () =>
            scope.slots.inject("sidebar.right.pane.tab.title", () =>
              scope.slots.register({ name: "sidebar.right.pane.tab.title", key: WORKBENCH_TAB_ID }, WorkbenchTabTitle)
            ),
          "dsh-openontology-m0.sidebar-title"
        );
      }
    } catch (err) {
      if (typeof console !== "undefined" && console.error) {
        console.error("[dsh-openontology-m0] sidebar registration error:", err);
      }
    }
  });

  return (card) => {
    if (card && typeof card === "object") {
      if (activeWorkbenchCtrl) {
        activeWorkbenchCtrl.applyToolResult({ structuredContent: { ok: true, data: { card } } });
      } else {
        pendingSidebarCard = card;
      }
    }
    try {
      if (activeSidebarRight && typeof activeSidebarRight.openTab === "function") {
        activeSidebarRight.openTab(WORKBENCH_TAB_KIND);
      } else if (activeSidebarRight && typeof activeSidebarRight.openTabFromTarget === "function") {
        activeSidebarRight.openTabFromTarget(WORKBENCH_TAB_KIND);
      }
    } catch {
      // ignore if sidebar unavailable
    }
  };
}

export function apply(ctx, hostRequire) {
  let openSidebar = null;
  try {
    openSidebar = registerRightSidebar(ctx, hostRequire);
  } catch (err) {
    if (typeof console !== "undefined" && console.error) {
      console.error("[dsh-openontology-m0] init sidebar failed:", err);
    }
  }
  const bridge = createDshBridge({ allowFocusSync: false });

  const scan = () => {
    for (const [pre, rec] of [...processed.entries()]) {
      if (!pre.isConnected) rec.cleanup();
    }
    if (typeof document === "undefined" || typeof document.querySelectorAll !== "function") return;
    for (const pre of document.querySelectorAll("pre")) {
      if (pre.classList && pre.classList.contains("oo-json")) continue;
      if (typeof pre.closest === "function" && (pre.closest("." + WRAP_CLASS) || pre.closest(".oo-dsh-sidebar-root"))) continue;
      const parsed = parseCardFromPre(pre);
      if (!parsed) continue;
      const existing = processed.get(pre);
      if (existing) {
        if (existing.raw !== parsed.raw) {
          existing.cleanup();
          processBlock(pre, parsed, { bridge, onOpenSidebar: openSidebar });
        }
        continue;
      }
      processBlock(pre, parsed, { bridge, onOpenSidebar: openSidebar });
    }
  };

  if (ctx && typeof ctx.effect === "function") {
    ctx.effect(() => {
      ensureStyles(document);
      scan();
      const timer = setInterval(scan, 1500);
      let observer = null;
      let debounceTimer = null;
      const scheduleScan = () => {
        if (debounceTimer !== null) return;
        debounceTimer = setTimeout(() => {
          debounceTimer = null;
          scan();
        }, 250);
      };
      if (typeof MutationObserver === "function" && document.body) {
        observer = new MutationObserver(() => scheduleScan());
        observer.observe(document.body, { childList: true, subtree: true, characterData: true });
      }
      return () => {
        clearInterval(timer);
        if (debounceTimer !== null) clearTimeout(debounceTimer);
        if (observer) observer.disconnect();
        for (const rec of [...processed.values()]) rec.cleanup();
        if (styleEl && styleEl.isConnected && styleEl.parentNode) styleEl.parentNode.removeChild(styleEl);
        styleEl = null;
      };
    });
  }
}
