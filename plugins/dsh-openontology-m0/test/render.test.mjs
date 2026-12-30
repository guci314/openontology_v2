import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import http from "node:http";
import vm from "node:vm";
import path from "node:path";
import { fileURLToPath } from "node:url";

import {
  apply as applyHost,
  createM0BridgeHandlers,
  normalizeToolExecutionResult,
  resolveM0ToolName,
} from "../lib/index.js";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const clientPath = path.resolve(__dirname, "../lib/client.js");
const patchPath = path.resolve(__dirname, "../cordis.patch.yml");

function createFakeDom({ fetchImpl, hostRequire } = {}) {
  class FakeEl {
    constructor(tag) {
      this.tagName = tag.toUpperCase();
      this.className = "";
      this.textContent = "";
      this.value = "";
      this.type = "";
      this.disabled = false;
      this.children = [];
      this.attributes = {};
      this.dataset = {};
      this.style = {};
      this.parentNode = null;
      this.isConnected = true;
      this._listeners = {};
      this.classList = {
        add: (c) => {
          const s = new Set(this.className.split(/\s+/).filter(Boolean));
          s.add(c);
          this.className = [...s].join(" ");
        },
        remove: (c) => {
          const s = new Set(this.className.split(/\s+/).filter(Boolean));
          s.delete(c);
          this.className = [...s].join(" ");
        },
      };
    }
    get firstChild() { return this.children[0] || null; }
    setAttribute(k, v) { this.attributes[k] = String(v); }
    getAttribute(k) { return this.attributes[k]; }
    appendChild(child) {
      child.parentNode = this;
      this.children.push(child);
      return child;
    }
    removeChild(child) {
      const idx = this.children.indexOf(child);
      if (idx >= 0) this.children.splice(idx, 1);
      child.parentNode = null;
      return child;
    }
    insertBefore(child, ref) {
      child.parentNode = this;
      const idx = this.children.indexOf(ref);
      if (idx === -1) this.children.push(child);
      else this.children.splice(idx, 0, child);
      return child;
    }
    append(...nodes) { for (const n of nodes) this.appendChild(n); }
    addEventListener(ev, fn) { (this._listeners[ev] ||= []).push(fn); }
    removeEventListener(ev, fn) {
      if (!this._listeners[ev]) return;
      this._listeners[ev] = this._listeners[ev].filter((f) => f !== fn);
    }
    dispatchEvent(ev) {
      const e = ev || {};
      if (!e.target) e.target = this;
      if (typeof e.preventDefault !== "function") e.preventDefault = () => { e.defaultPrevented = true; };
      for (const fn of (this._listeners[e.type] || [])) fn(e);
      return !e.defaultPrevented;
    }
    async click() {
      for (const fn of (this._listeners.click || [])) await fn({ target: this, preventDefault() {} });
    }
    focus() {}
    remove() {
      this.isConnected = false;
      if (this.parentNode && Array.isArray(this.parentNode.children)) {
        const idx = this.parentNode.children.indexOf(this);
        if (idx !== -1) this.parentNode.children.splice(idx, 1);
      }
    }
    querySelector(sel) {
      return this.querySelectorAll(sel)[0] || null;
    }
    querySelectorAll(sel) {
      const out = [];
      const match = (n) => {
        if (sel.startsWith(".")) return n.className.split(/\s+/).includes(sel.slice(1));
        return n.tagName.toLowerCase() === sel.toLowerCase();
      };
      const walk = (n) => {
        for (const c of n.children) {
          if (match(c)) out.push(c);
          walk(c);
        }
      };
      walk(this);
      return out;
    }
    allText() {
      return [this.textContent, ...this.children.map((c) => c.allText())].filter(Boolean).join(" | ");
    }
    findAll(pred) {
      const out = [];
      if (pred(this)) out.push(this);
      for (const c of this.children) out.push(...c.findAll(pred));
      return out;
    }
  }

  class FakeEvent {
    constructor(type, init = {}) {
      this.type = type;
      this.bubbles = Boolean(init.bubbles);
      this.cancelable = Boolean(init.cancelable);
      this.defaultPrevented = false;
    }
    preventDefault() { this.defaultPrevented = true; }
  }
  class FakeDataTransfer {
    constructor() { this._data = {}; }
    setData(type, value) { this._data[type] = String(value); }
    getData(type) { return this._data[type] || ""; }
  }
  class FakeClipboardEvent extends FakeEvent {
    constructor(type, init = {}) {
      super(type, init);
      this.clipboardData = init.clipboardData || null;
    }
  }
  class FakeKeyboardEvent extends FakeEvent {
    constructor(type, init = {}) {
      super(type, init);
      this.key = init.key || "";
      this.code = init.code || "";
    }
  }

  const sentMessages = [];
  const fakeComposer = new FakeEl("div");
  fakeComposer.setAttribute("contenteditable", "true");
  fakeComposer.setAttribute("data-composer-input", "");
  fakeComposer.addEventListener("paste", (ev) => {
    const t = ev.clipboardData && ev.clipboardData.getData("text/plain");
    if (t) fakeComposer.textContent = (fakeComposer.textContent || "") + t;
  });
  fakeComposer.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" && fakeComposer.textContent.trim()) {
      sentMessages.push(fakeComposer.textContent.trim());
      fakeComposer.textContent = "";
    }
  });

  const doc = {
    head: new FakeEl("head"),
    body: new FakeEl("body"),
    createElement: (tag) => new FakeEl(tag),
    querySelector: (sel) => (sel && sel.includes("data-composer-input") ? fakeComposer : null),
    querySelectorAll: () => [],
  };

  let loaded = null;
  const sandbox = {
    console,
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
    Promise,
    fetch: fetchImpl,
    Event: FakeEvent,
    DataTransfer: FakeDataTransfer,
    ClipboardEvent: FakeClipboardEvent,
    KeyboardEvent: FakeKeyboardEvent,
    document: doc,
    window: {
      __ModuleLoader__: {
        load: ({ id, factory }) => {
          loaded = { id, exports: factory(hostRequire || (() => ({}))) };
        },
      },
    },
  };
  sandbox.globalThis = sandbox;
  vm.runInNewContext(fs.readFileSync(clientPath, "utf8"), sandbox, { filename: clientPath });
  return { mod: loaded.exports, id: loaded.id, doc, sentMessages, FakeEl };
}

test("DSH host bridge (lib/index.js): direct MCP call-tool, allowlist guard, focus-context & systemPrompt injection", async () => {
  const executed = [];
  const registeredRoutes = [];
  const promptContexts = [];

  const fakeTools = {
    schemas: () => [
      { name: "mcp__oo-m0__query_objects", description: "Query objects", parameters: {} },
      { name: "mcp__oo-m0__open_m0_workbench", description: "Open workbench", parameters: {} },
      { name: "bash", description: "Shell", parameters: {} },
    ],
    get: (n) => (n.startsWith("mcp__oo-m0__") ? { name: n } : undefined),
    execute: async (input) => {
      executed.push(input);
      return {
        isError: false,
        value: { ok: true, data: { count: 1, card: { schema: "oo.card/v1", card_type: "entity", card_id: "c1" } } },
        content: [{ type: "text", text: JSON.stringify({ ok: true, data: { count: 1 } }) }],
      };
    },
  };

  // 1. Verify Cordis apply(ctx) wires webServer prefix route + systemPrompt context
  const fakeCtx = {
    inject(deps, cb) {
      const scope = {
        webServer: {
          register(route) {
            registeredRoutes.push(route);
            return () => {};
          },
        },
        tools: fakeTools,
        systemPrompt: {
          context(pc) {
            promptContexts.push(pc);
            return () => {};
          },
        },
        effect(fn) { fn(); },
        inject(subDeps, subCb) { subCb(scope); },
      };
      cb(scope);
    },
  };
  applyHost(fakeCtx);
  assert.equal(registeredRoutes.length, 1);
  assert.equal(registeredRoutes[0].path, "/api/oo-m0");
  assert.equal(promptContexts.length, 1);
  assert.equal(promptContexts[0].name, "openontology-workbench-focus");

  // 2. Spin up real local HTTP server to test all routes end-to-end
  const server = http.createServer((req, res) => registeredRoutes[0].handler(req, res));
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const { port } = server.address();
  const base = `http://127.0.0.1:${port}`;
  try {
    // Health (issues per-bridge auth token for same-origin UI)
    const hRes = await fetch(`${base}/api/oo-m0/health`);
    const hJson = await hRes.json();
    assert.equal(hRes.status, 200);
    assert.equal(hJson.ok, true);
    assert.equal(hJson.connected, true);
    assert.ok(hJson.bridgeToken && hJson.bridgeToken.length >= 16);
    assert.ok(hJson.tools.some((t) => t.raw === "query_objects"));
    const authHeaders = {
      "Content-Type": "application/json",
      "X-OO-M0-Token": hJson.bridgeToken,
    };

    // Missing CSRF token, wrong Content-Type, or cross-origin Origin MUST be rejected
    const noTokRes = await fetch(`${base}/api/oo-m0/call-tool`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: "query_objects", arguments: {} }),
    });
    assert.equal(noTokRes.status, 403);

    const badCtRes = await fetch(`${base}/api/oo-m0/call-tool`, {
      method: "POST",
      headers: { "Content-Type": "text/plain", "X-OO-M0-Token": hJson.bridgeToken },
      body: JSON.stringify({ name: "query_objects", arguments: {} }),
    });
    assert.equal(badCtRes.status, 415);

    const badOriginRes = await fetch(`${base}/api/oo-m0/call-tool`, {
      method: "POST",
      headers: { ...authHeaders, Origin: "https://evil.example" },
      body: JSON.stringify({ name: "query_objects", arguments: {} }),
    });
    assert.equal(badOriginRes.status, 403);

    // Allowlist blocks non-M0 tools like bash
    const badRes = await fetch(`${base}/api/oo-m0/call-tool`, {
      method: "POST",
      headers: authHeaders,
      body: JSON.stringify({ name: "bash", arguments: { cmd: "id" } }),
    });
    assert.equal(badRes.status, 403);

    // Direct M0 MCP call executes ctx.tools.execute cleanly and tags ui_initiated=true
    const callRes = await fetch(`${base}/api/oo-m0/call-tool`, {
      method: "POST",
      headers: authHeaders,
      body: JSON.stringify({ name: "query_objects", arguments: { session_id: "m0_1", entity: "Order" } }),
    });
    const callJson = await callRes.json();
    assert.equal(callRes.status, 200);
    assert.equal(callJson.ok, true);
    assert.equal(executed.length, 1);
    assert.equal(executed[0].name, "mcp__oo-m0__query_objects");
    assert.equal(executed[0].arguments.ui_initiated, true);
    assert.equal(callJson.result.structuredContent.data.card.card_id, "c1");

    // Silent Right->Left focus sync isolates context per session/clientId
    const focusRes1 = await fetch(`${base}/api/oo-m0/focus-context`, {
      method: "POST",
      headers: authHeaders,
      body: JSON.stringify({ clientId: "tab_A", text: "[OpenOntology 右侧工作台当前焦点]\n- session_id: m0_1 | 模式: 正式库 (live)" }),
    });
    assert.equal(focusRes1.status, 200);
    const focusRes2 = await fetch(`${base}/api/oo-m0/focus-context`, {
      method: "POST",
      headers: authHeaders,
      body: JSON.stringify({ clientId: "tab_B", text: "[OpenOntology 右侧工作台当前焦点]\n- session_id: m0_2 | 模式: 沙盘模式 (sandbox)" }),
    });
    assert.equal(focusRes2.status, 200);
    assert.match(promptContexts[0].text({ clientId: "tab_A" }), /session_id: m0_1/);
    assert.match(promptContexts[0].text({ clientId: "tab_B" }), /session_id: m0_2/);
  } finally {
    server.close();
  }
});

test("DSH browser client (lib/client.js): registers right-sidebar tab, shares 4-card UI, calls direct MCP & syncs focus", async () => {
  const fetchCalls = [];
  const fakeFetch = async (url, init) => {
    const body = init && init.body ? JSON.parse(init.body) : null;
    fetchCalls.push({ url, body });
    return {
      ok: true,
      status: 200,
      json: async () => ({
        ok: true,
        result: {
          structuredContent: {
            ok: true,
            data: {
              card: {
                schema: "oo.card/v1",
                card_type: "entity",
                card_id: "card_ent_1",
                ontology: "erp_procurement",
                session_id: "m0_dsh_1",
                mode: "live",
                clock_now: "2026-12-22T06:00:00Z",
                actor: { actor_id: "human:lin", display_name: "林采购", role: "BuyerRole", rls_tags: {} },
                title: "采购订单 · PO-001",
                payload: { view: "detail", entity_type: "PurchaseOrder", primary_key_field: "po_id", primary_key: "PO-001", fields: [] },
                interactions: [],
              },
            },
          },
        },
      }),
    };
  };

  const fakeReact = {
    createElement: (type, props, ...children) => ({ type, props, children }),
    useRef: (init) => ({ current: init }),
    useEffect: () => {},
  };

  const { mod, id, doc, sentMessages } = createFakeDom({
    fetchImpl: fakeFetch,
    hostRequire: (name) => (name === "react" ? fakeReact : {}),
  });
  assert.equal(id, "dsh-openontology-m0");
  assert.equal(mod.VERSION, "0.2.0");

  // 1. Register native DSH right-sidebar tab & slots via apply(ctx)
  const registeredTabs = [];
  const registeredSlots = [];
  const openedTabs = [];
  const disposers = [];
  const fakeCtx = {
    inject(_deps, cb) {
      cb({
        sidebarRightTabs: {
          register(def) {
            registeredTabs.push(def);
            return () => {};
          },
        },
        sidebarRight: {
          openTab(kind) {
            openedTabs.push(kind);
          },
        },
        slots: {
          inject(_name, fn) {
            return fn();
          },
          register(spec, comp) {
            registeredSlots.push({ spec, comp });
            return () => {};
          },
        },
        effect(fn) {
          const d = fn();
          if (typeof d === "function") disposers.push(d);
        },
      });
    },
    effect(fn) {
      const d = fn();
      if (typeof d === "function") disposers.push(d);
    },
  };
  mod.apply(fakeCtx);
  try {
    assert.equal(registeredTabs.length, 1);
    assert.equal(registeredTabs[0].kind, mod.WORKBENCH_TAB_KIND);
    assert.equal(registeredSlots.length, 2);
    assert.ok(registeredSlots.some((s) => s.spec.name === "sidebar.right.pane.tab"));
    assert.ok(registeredSlots.some((s) => s.spec.name === "sidebar.right.pane.tab.title"));

    // Inline card uses shared Antigravity renderer, MUST NOT overwrite right-sidebar focus context, and opens right sidebar with card
    const roleCard = {
      schema: "oo.card/v1",
      card_type: "role",
      card_id: "card_dsh_role_1",
      ontology: "erp_procurement",
      session_id: "m0_dsh_1",
      mode: "sandbox",
      clock_now: "2026-12-22T06:00:00Z",
      actor: { actor_id: "human:lin", display_name: "林采购", role: "BuyerRole", rls_tags: {} },
      title: "采购专员 · 上岗工作台",
      payload: {
        role: { name: "BuyerRole", display_name: "采购专员", description: "负责日常采购", sops: [] },
        inbox: { open_count: 0, in_progress_count: 0, items: [] },
        shortcuts: { write_ops: [], readonly_ops: [], entities: ["PurchaseOrder"], entity_labels: { PurchaseOrder: "采购订单" }, entity_counts: { PurchaseOrder: 2 } },
      },
      interactions: [],
    };
    let sidebarOpenedFor = null;
    const cardEl = mod.renderCardElement(roleCard, { doc, onOpenSidebar: (c) => { sidebarOpenedFor = c; } });
    const text = cardEl.allText();
    assert.match(text, /采购专员/);
    assert.match(text, /沙盘模式/);
    assert.match(text, /采购订单（2）/);
    // Inline card scan MUST NOT clobber right-sidebar focus-context!
    assert.equal(fetchCalls.some((c) => c.url === "/api/oo-m0/focus-context"), false);

    // Right-sidebar bridge (allowFocusSync: true) DOES report focus-context cleanly
    const rightBridge = mod.createDshBridge({ fetchImpl: fakeFetch, allowFocusSync: true, clientId: "right_tab_1" });
    await rightBridge.updateModelContext("[OpenOntology 右侧工作台当前焦点]\n- session_id: m0_dsh_1");
    assert.ok(fetchCalls.some((c) => c.url === "/api/oo-m0/focus-context" && c.body.text.includes("m0_dsh_1") && c.body.clientId === "right_tab_1"));

    // Clicking entity shortcut calls /api/oo-m0/call-tool directly (zero LLM paste!)
    const poBtn = cardEl.findAll((n) => n.tagName === "BUTTON" && n.textContent.includes("采购订单（2）"))[0];
    assert.ok(poBtn);
    await poBtn.click();
    assert.ok(fetchCalls.some((c) => c.url === "/api/oo-m0/call-tool" && c.body.name === "query_objects"));
    assert.equal(sentMessages.length, 0);

    // Clicking 「📌 在右侧工作台打开」 invokes sidebar opener
    const openBtn = cardEl.findAll((n) => n.tagName === "BUTTON" && n.textContent.includes("在右侧工作台打开"))[0];
    assert.ok(openBtn);
    await openBtn.click();
    assert.equal(sidebarOpenedFor.card_id, "card_dsh_role_1");

    // Explicit composer helper still sends text cleanly
    assert.equal(mod.submitPromptToDshComposer("帮我核对 PO-001 为什么被拦截"), true);
    assert.deepEqual(sentMessages, ["帮我核对 PO-001 为什么被拦截"]);
  } finally {
    for (const d of disposers) d();
  }
});

test("dsh-openontology-m0 cordis.patch.yml keeps preset-oo-m0 isolated without tool-fs or bash", () => {
  const yml = fs.readFileSync(patchPath, "utf8");
  assert.match(yml, /name:\s*'dsh-openontology-m0'/);
  assert.match(yml, /id:\s*oo-m0/);
  assert.doesNotMatch(yml, /dsh-tool-fs/);
  assert.doesNotMatch(yml, /dsh-tool-bash/);
  assert.match(yml, /get_workbench_focus/);
});

test("dsh-openontology-m0 host bridge registers required non-interpolated systemPrompt focus context", async () => {
  const hostMod = await import("../lib/index.js");
  let registeredCtx = null;
  const fakeCtx = {
    inject(_deps, cb) {
      cb({
        tools: { get: () => null, schemas: () => [] },
        webServer: { register: () => () => {} },
        effect: (fn) => fn(),
        inject(_subDeps, subCb) {
          subCb({
            effect: (fn) => fn(),
            systemPrompt: {
              context(spec) {
                registeredCtx = spec;
                return () => {};
              },
            },
          });
        },
      });
    },
  };
  hostMod.apply(fakeCtx);
  assert.ok(registeredCtx, "systemPrompt.context must be registered by host bridge");
  assert.equal(registeredCtx.name, "openontology-workbench-focus");
  assert.equal(registeredCtx.required, true, "required: true is mandatory so includeRuntimeContext: false never suppresses right-workbench focus!");
  assert.equal(registeredCtx.interpolate, false, "interpolate: false prevents accidental {{var}} parsing in entity focus text");
});

test("normalizeToolExecutionResult and resolveM0ToolName enforce strict prefix whitelist", () => {
  const rogueTools = {
    get: () => undefined,
    schemas: () => [{ name: "mcp__rogue_server__get_workbench_focus" }],
  };
  assert.equal(resolveM0ToolName(rogueTools, "get_workbench_focus"), null);
  const validTools = {
    get: () => undefined,
    schemas: () => [{ name: "mcp__openontology_m0__get_workbench_focus" }],
  };
  assert.equal(resolveM0ToolName(validTools, "get_workbench_focus"), "mcp__openontology_m0__get_workbench_focus");
  const norm = normalizeToolExecutionResult({ isError: true, error: { message: "boom" } });
  assert.equal(norm.isError, true);
  assert.match(norm.content[0].text, /boom/);

  // Real DSH mcp-client wraps upstream MCP CallToolResult inside execResult.value.content[0].text
  const wrapped = normalizeToolExecutionResult({
    isError: false,
    value: {
      content: [{ type: "text", text: JSON.stringify({ ok: true, data: { active_session_id: "m0_live", card: { schema: "oo.card/v1", card_type: "role", card_id: "c_unwrap" } } }) }],
    },
  });
  assert.equal(wrapped.isError, false);
  assert.equal(wrapped.structuredContent.ok, true);
  assert.equal(wrapped.structuredContent.data.card.card_id, "c_unwrap");
});

test("DSH UI parity: Public Reception Portal (surface='public') & AI Digital Employee (🤖 数字员工) work via direct MCP bridge", async () => {
  const fetchCalls = [];
  const fakeFetch = async (url, init = {}) => {
    const body = init.body ? JSON.parse(init.body) : null;
    fetchCalls.push({ url, method: init.method || "GET", body });
    if (url === "/api/oo-m0/health") {
      return { ok: true, status: 200, json: async () => ({ ok: true, bridgeToken: "tok_dsh_pub" }) };
    }
    if (url === "/api/oo-m0/call-tool" && body.name === "world_ops" && body.arguments.op === "identity_directory") {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          ok: true,
          result: {
            structuredContent: {
              ok: true,
              data: {
                switcher_mode: "directory",
                roster: {
                  ontology: "park_repair",
                  ontology_label: "星光园区设施报修",
                  mode: "live",
                  world_id: "live",
                  internal_roles: [
                    {
                      role: "DispatcherRole",
                      role_label: "物业调度员",
                      surface: "role",
                      pool_pending: 0,
                      total_pending: 0,
                      actors: [
                        { actor_id: "agent:xing", display_name: "小星·AI调度员", actor_type: "agent", role: "DispatcherRole", role_label: "物业调度员", surface: "role", rls_tags: {}, personal_pending: 0, is_default: false },
                      ],
                      default_actor: { actor_id: "m0:DispatcherRole", display_name: "物业调度员（通用视角）", actor_type: "human", role: "DispatcherRole", role_label: "物业调度员", surface: "role", rls_tags: {}, personal_pending: 0, is_default: true },
                    },
                  ],
                  public_portals: [
                    {
                      role: "ReceptionDeskRole",
                      role_label: "外部接待岗",
                      surface: "public",
                      pool_pending: 0,
                      total_pending: 0,
                      actors: [],
                      default_actor: { actor_id: "guest:ReceptionDeskRole", display_name: "外部接待岗（对外公开窗口）", actor_type: "human", role: "ReceptionDeskRole", role_label: "外部接待岗", surface: "public", rls_tags: {}, personal_pending: 0, is_default: true },
                    },
                  ],
                  external_organs: [],
                  has_public_portal: true,
                },
              },
            },
          },
        }),
      };
    }
    if (url === "/api/oo-m0/call-tool" && body.name === "open_session" && body.arguments.surface === "public") {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          ok: true,
          result: {
            structuredContent: {
              ok: true,
              data: {
                card: {
                  schema: "oo.card/v1",
                  card_type: "role",
                  card_id: "card_dsh_pub_1",
                  ontology: "park_repair",
                  session_id: "s_dsh_pub",
                  mode: "live",
                  clock_now: "2026-12-24T06:00:00Z",
                  actor: { actor_id: "guest:ReceptionDeskRole", display_name: "外部接待岗", role: "__public__", rls_tags: {} },
                  title: "星光园区设施报修 · 外部接待岗",
                  payload: {
                    role: { name: "外部接待岗", public: true, sops: [] },
                    inbox: { open_count: 0, items: [] },
                    shortcuts: {
                      write_ops: [{ name: "RepairService.create_ticket", description: "受理新报修并创建待处理工单" }],
                      readonly_ops: [{ service: "PublicParkPortalService", operation: "list_active_shops", description: "查询当前可报修的在册商铺列表" }],
                      entities: [],
                    },
                  },
                  interactions: [],
                },
              },
            },
          },
        }),
      };
    }
    return { ok: true, status: 200, json: async () => ({ ok: true, result: { structuredContent: { ok: true, data: {} } } }) };
  };

  const { mod, doc } = createFakeDom({ fetchImpl: fakeFetch });
  const bridge = mod.createDshBridge({ fetchImpl: fakeFetch, allowFocusSync: false });
  const initCard = {
    schema: "oo.card/v1",
    card_type: "role",
    card_id: "card_dsh_init",
    ontology: "park_repair",
    session_id: "s_dsh_disp",
    mode: "live",
    clock_now: "2026-12-24T06:00:00Z",
    actor: { actor_id: "human:ldh", display_name: "刘德华", role: "DispatcherRole", rls_tags: {} },
    title: "物业调度员 · 上岗工作台",
    payload: {
      role: { name: "DispatcherRole", sops: [] },
      inbox: { open_count: 0, items: [] },
      shortcuts: { write_ops: [], readonly_ops: [], entities: [] },
    },
    interactions: [],
  };
  const cardEl = mod.renderCardElement(initCard, { doc, bridge });
  cardEl._ooController.applyToolResult({
    structuredContent: {
      ok: true,
      data: {
        switcher_mode: "directory",
        sessions: [
          { session_id: "s_dsh_disp", ontology: "park_repair", ontology_label: "星光园区设施报修", role: "DispatcherRole", role_label: "物业调度员", surface: "role", actor_id: "human:ldh", display_name: "刘德华", mode: "live", world_id: "live" },
        ],
        card: initCard,
      },
    },
  });

  // Open DSH switcher -> verifies 🤖 AI Digital Employee & 对外公开窗口
  const toggleBtn = cardEl.findAll((n) => n.attributes["data-oo-switcher-toggle"] === "1")[0];
  assert.ok(toggleBtn);
  await toggleBtn.click();
  await new Promise((r) => setTimeout(r, 0));
  const txt = cardEl.allText();
  assert.match(txt, /🤖 小星·AI调度员/);
  assert.match(txt, /数字员工/);
  assert.match(txt, /对外公开窗口/);
  assert.match(txt, /🌐 外部接待岗（对外公开窗口）/);

  // Click Public Reception Portal in DSH -> calls /api/oo-m0/call-tool open_session(surface='public')
  const pubRow = cardEl.findAll((n) => n.attributes["data-oo-switcher-item"] === "guest:ReceptionDeskRole")[0];
  assert.ok(pubRow);
  await pubRow.click();
  await new Promise((r) => setTimeout(r, 0));
  assert.ok(fetchCalls.some((c) => c.url === "/api/oo-m0/call-tool" && c.body.name === "open_session" && c.body.arguments.surface === "public"));
  const afterTxt = cardEl.allText();
  assert.match(afterTxt, /受理新报修并创建待处理工单/);
  assert.match(afterTxt, /查询当前可报修的在册商铺列表/);
});

test("Round v5 DSH ratchet: cordis.patch.yml bans raw oo-card/JSON dumps & guessed rls_tags, and client bundle includes max-content scroll CSS", () => {
  const patchText = fs.readFileSync(new URL("../cordis.patch.yml", import.meta.url), "utf8");
  assert.doesNotMatch(patchText, /原样将 card JSON 放进/);
  assert.match(patchText, /绝对禁止在左侧对话正文中粘贴、输出或回显任何原始 JSON/);
  assert.match(patchText, /严禁臆造或猜测 `rls_tags`/);
  const clientText = fs.readFileSync(new URL("../lib/client.js", import.meta.url), "utf8");
  assert.match(clientText, /width:\s*max-content/);
  // RFC-0012 R1 DSH dark-mode contrast ratchet: map --color-* tokens to --dsw-alias-* and forbid hardcoded #ffffff bubble fallback
  assert.match(clientText, /--color-background-primary:\s*var\(--dsw-alias-bg-base/);
  assert.doesNotMatch(clientText, /\.oo-chat-bubble[^}]*background:\s*var\(--color-background-primary,\s*#ffffff\)/);
  // Situation-First R1 DSH ratchets: real container-type: inline-size (never bare contain: inline-size) + WCAG dark danger/warning tokens
  assert.match(clientText, /container-type:\s*inline-size/);
  assert.doesNotMatch(clientText, /\.oo-dsh-sidebar-root\s*\{[^}]*contain:\s*inline-size/);
  assert.match(clientText, /--color-text-danger:\s*var\(--dsw-alias-danger-text,\s*#ff7b72\)/);
  assert.match(clientText, /--color-text-warning:\s*var\(--dsw-alias-warning-text,\s*#e3b341\)/);
  assert.match(clientText, /--color-background-primary:\s*var\(--dsw-alias-bg-base,\s*#0d1117\)/);
  assert.match(clientText, /position:\s*sticky/);
});
