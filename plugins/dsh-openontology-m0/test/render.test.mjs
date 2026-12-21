import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const clientPath = path.resolve(__dirname, "../lib/client.js");

function createFakeDom(options = {}) {
  const rich = options.rich === true;
  class FakeEl {
    constructor(tag) {
      this.tagName = tag.toUpperCase();
      this.className = "";
      this.textContent = "";
      this.children = [];
      this.attributes = {};
      this.style = {};
      this.parentNode = null;
      this.isConnected = true;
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
      this._listeners = {};
    }
    setAttribute(k, v) { this.attributes[k] = String(v); }
    getAttribute(k) { return this.attributes[k]; }
    appendChild(child) {
      child.parentNode = this;
      this.children.push(child);
      return child;
    }
    insertBefore(child, ref) {
      child.parentNode = this;
      const idx = this.children.indexOf(ref);
      if (idx === -1) this.children.push(child);
      else this.children.splice(idx, 0, child);
      return child;
    }
    querySelector(sel) {
      if (sel === "button") return this.findAll((n) => n.tagName === "BUTTON")[0] || null;
      return null;
    }
    append(...nodes) { for (const n of nodes) this.appendChild(n); }
    addEventListener(ev, fn) { (this._listeners[ev] ||= []).push(fn); }
    dispatchEvent(ev) {
      const e = ev || {};
      if (!e.target) e.target = this;
      for (const fn of (this._listeners[e.type] || [])) fn(e);
      return !e.defaultPrevented;
    }
    focus() {}
    remove() {
      this.isConnected = false;
      if (this.parentNode && Array.isArray(this.parentNode.children)) {
        const idx = this.parentNode.children.indexOf(this);
        if (idx !== -1) this.parentNode.children.splice(idx, 1);
      }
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
    click() {
      for (const fn of (this._listeners.click || [])) fn({ target: this });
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
    constructor() { this._data = {}; this.items = []; }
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
      this.metaKey = Boolean(init.metaKey);
      this.ctrlKey = Boolean(init.ctrlKey);
      this.shiftKey = Boolean(init.shiftKey);
      this.altKey = Boolean(init.altKey);
    }
  }

  let lastComposerValue = "";
  let composerMode = "";
  let pasteCount = 0;
  const sentMessages = [];
  const fakeTextarea = new FakeEl("textarea");
  fakeTextarea.value = "";
  fakeTextarea.dispatchEvent = (ev) => {
    if (ev && ev.type === "input") {
      lastComposerValue = fakeTextarea.value;
      composerMode = "textarea";
    }
    return true;
  };
  fakeTextarea.focus = () => {};

  // Mirrors the DSH Web composer: a contenteditable Lexical host that consumes a
  // synthetic paste event carrying clipboardData text/plain and inserts it at
  // the caret (appending to any existing draft, like Lexical does).
  const fakeComposer = new FakeEl("div");
  fakeComposer.setAttribute("contenteditable", "true");
  fakeComposer.setAttribute("data-composer-input", "");
  fakeComposer.addEventListener("paste", (ev) => {
    const dt = ev.clipboardData;
    const text = dt && typeof dt.getData === "function" ? dt.getData("text/plain") : "";
    if (text) {
      fakeComposer.textContent = (fakeComposer.textContent || "") + text;
      lastComposerValue = fakeComposer.textContent;
      composerMode = "contenteditable";
      pasteCount += 1;
      if (typeof ev.preventDefault === "function") ev.preventDefault();
    }
  });
  // The composer's own Enter keymap submits the draft and clears the editor.
  fakeComposer.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter") {
      if (typeof ev.preventDefault === "function") ev.preventDefault();
      const text = (fakeComposer.textContent || "").trim();
      if (text) {
        sentMessages.push(text);
        fakeComposer.textContent = "";
        lastComposerValue = "";
        composerMode = "sent";
      }
    }
  });

  let loadedModule = null;
  const sandbox = {
    console,
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
    Event: FakeEvent,
    navigator: {},
    document: {
      head: new FakeEl("head"),
      body: new FakeEl("body"),
      createElement: (tag) => new FakeEl(tag),
      querySelector: (sel) => {
        if (!sel) return null;
        if (sel.includes("data-composer-input") || sel.includes("contenteditable")) return rich ? fakeComposer : null;
        if (sel.includes("textarea")) return rich ? null : fakeTextarea;
        return null;
      },
      querySelectorAll: () => [],
      dispatchEvent: () => true,
    },
    window: {
      __ModuleLoader__: {
        load: ({ id, factory }) => {
          loadedModule = { id, exports: factory(() => ({})) };
        },
      },
      HTMLTextAreaElement: { prototype: {} },
    },
  };
  if (rich) {
    sandbox.DataTransfer = FakeDataTransfer;
    sandbox.ClipboardEvent = FakeClipboardEvent;
    sandbox.KeyboardEvent = FakeKeyboardEvent;
  }
  vm.runInNewContext(fs.readFileSync(clientPath, "utf8"), sandbox, { filename: clientPath });
  return {
    loadedModule,
    fakeTextarea,
    fakeComposer,
    getComposerValue: () => lastComposerValue,
    getComposerMode: () => composerMode,
    getPasteCount: () => pasteCount,
    getSentMessages: () => sentMessages,
  };
}

test("dsh-openontology-m0 client renders Role, Entity (FSM+masked), and Service (dry_run Diff) cards safely", () => {
  const { loadedModule } = createFakeDom();
  assert.equal(loadedModule.id, "dsh-openontology-m0");
  assert.equal(loadedModule.exports.name, "openontology-m0-cards");
  const { renderCardElement } = loadedModule.exports;

  // 1. Role workbench card (SANDBOX)
  const roleCard = {
    schema: "oo.card/v1",
    card_type: "role",
    card_id: "c1",
    ontology: "warehouse_ops",
    session_id: "m0_1",
    mode: "sandbox",
    clock_now: "2026-12-16T23:45:00+08:00",
    actor: { actor_id: "human:wang", role: "WarehouseManager", rls_tags: { warehouse: "SH-01" } },
    title: "WarehouseManager · 上岗工作台",
    subtitle: "warehouse_ops · warehouse=SH-01 · SANDBOX",
    payload: {
      role: { name: "WarehouseManager", description: "负责库房管理", sops: [{ name: "ship", trigger: "出库单", instructions: "先查库存再出库" }] },
      inbox: { open_count: 1, in_progress_count: 0, items: [{ item_id: "WI-1", status: "OPEN", summary: "Ship SO-102", actions: [] }] },
      shortcuts: { write_ops: [{ name: "WarehouseService.ship_order" }], readonly_ops: [{ service: "WarehouseService", operation: "check_stock" }] },
    },
    interactions: [],
  };
  const roleEl = renderCardElement(roleCard, JSON.stringify(roleCard));
  assert.equal(roleEl.getAttribute("data-oo-card-type"), "role");
  assert.equal(roleEl.getAttribute("data-oo-card-mode"), "sandbox");
  const roleTxt = roleEl.allText();
  assert.match(roleTxt, /SANDBOX 沙盘/);
  assert.match(roleTxt, /WI-1/);
  assert.match(roleTxt, /WarehouseService\.check_stock/);

  // 2. Entity detail card with FSM + masked field
  const entCard = {
    schema: "oo.card/v1",
    card_type: "entity",
    card_id: "c2",
    ontology: "warehouse_ops",
    session_id: "m0_1",
    mode: "live",
    clock_now: "2026-12-16T23:45:00+08:00",
    actor: { actor_id: "human:wang", role: "WarehouseManager", rls_tags: { warehouse: "SH-01" } },
    title: "SalesOrder · SO-102",
    subtitle: "当前状态：confirmed",
    payload: {
      view: "detail",
      entity_type: "SalesOrder",
      primary_key_field: "order_id",
      primary_key: "SO-102",
      fields: [
        { name: "order_id", value: "SO-102", type: "str", masked: false, rls: false, ref_target: null },
        { name: "contact_phone", value: "***", type: "str", masked: true, rls: false, ref_target: null },
      ],
      fsm: {
        status_field: "status",
        current: "confirmed",
        legal_next: ["shipped", "cancelled"],
        transitions: { draft: ["confirmed"], confirmed: ["shipped", "cancelled"], shipped: [] },
      },
      available_actions: [{ action: "SalesOrder.mark_shipped" }],
    },
    interactions: [],
  };
  const entEl = renderCardElement(entCard, JSON.stringify(entCard));
  const entTxt = entEl.allText();
  assert.match(entTxt, /confirmed ●/);
  assert.match(entTxt, /shipped →/);
  assert.match(entTxt, /🔒 masked/);
  assert.match(entTxt, /SalesOrder\.mark_shipped/);

  // 3. Service dry_run_preview card with Diff + params_hash
  const svcCard = {
    schema: "oo.card/v1",
    card_type: "service",
    card_id: "c3",
    ontology: "warehouse_ops",
    session_id: "m0_1",
    mode: "live",
    clock_now: "2026-12-16T23:45:00+08:00",
    actor: { actor_id: "human:wang", role: "WarehouseManager", rls_tags: { warehouse: "SH-01" } },
    title: "沙盘预览 · WarehouseService.ship_order",
    subtitle: "DRY_RUN",
    payload: {
      phase: "dry_run_preview",
      target: { name: "WarehouseService.ship_order", kind: "service_op", readonly: false },
      params: { order_id: "SO-102", qty: 10 },
      params_hash: "sha256:deadbeef",
      invariants_passed: true,
      diffs: [
        { entity_type: "SkuStock", entity_id: "SKU-A", op: "UPDATE", changes: [{ field: "available", before: 50, after: 40, masked: false }] },
      ],
    },
    interactions: [{ id: "commit", label: "确认提交执行", style: "primary", fallback_prompt: "确认提交" }],
  };
  const svcEl = renderCardElement(svcCard, JSON.stringify(svcCard));
  const svcTxt = svcEl.allText();
  assert.match(svcTxt, /沙盘预览/);
  assert.doesNotMatch(svcTxt, /DRY_RUN_PREVIEW/);
  assert.match(svcTxt, /sha256:deadbeef/);
  assert.match(svcTxt, /SkuStock:SKU-A/);
  assert.match(svcTxt, /确认提交执行/);
});

test("dsh-openontology-m0 regressions: table scroll wrap, Diff arrow, JSON toggle active state, danger button, rejected card, IN_PROGRESS inbox", () => {
  const { loadedModule } = createFakeDom();
  const { renderCardElement } = loadedModule.exports;

  // 1. Role card with IN_PROGRESS item + non-duplicate subheader
  const roleCard = {
    schema: "oo.card/v1",
    card_type: "role",
    card_id: "c_r",
    ontology: "coldchain_med",
    session_id: "m0_1",
    mode: "live",
    clock_now: "2026-12-16T23:45:00+08:00",
    actor: { actor_id: "human:sh_1", role: "WarehouseOperator", rls_tags: { warehouse_id: "WH-SH" } },
    title: "WarehouseOperator · 上岗工作台",
    subtitle: "coldchain_med · warehouse_id=WH-SH · LIVE", // legacy duplicate subtitle must be deduplicated
    payload: {
      role: { name: "WarehouseOperator", description: "库管", sops: [] },
      inbox: {
        open_count: 0,
        in_progress_count: 1,
        items: [{ item_id: "WI-IP-1", status: "IN_PROGRESS", summary: "正在发运", actions: [{ id: "complete_WI-IP-1", label: "标记完成", style: "primary" }] }],
      },
      shortcuts: { write_ops: [], readonly_ops: [] },
    },
    interactions: [],
  };
  const roleEl = renderCardElement(roleCard, JSON.stringify(roleCard));
  const subbar = roleEl.findAll((n) => n.className === "oo-subbar")[0];
  assert.equal(subbar.allText().split("coldchain_med").length - 1, 1, "subtitle should not duplicate ontology/mode");
  assert.ok(roleEl.findAll((n) => n.className.includes("oo-badge-warn") && n.textContent === "IN_PROGRESS").length === 1);

  // 2. Entity detail card with danger action & JSON toggle aria-pressed / oo-btn-on
  const entCard = {
    schema: "oo.card/v1",
    card_type: "entity",
    card_id: "c_e",
    ontology: "coldchain_med",
    session_id: "m0_1",
    mode: "live",
    clock_now: "2026-12-16T23:45:00+08:00",
    actor: { actor_id: "human:sh_1", role: "WarehouseOperator", rls_tags: {} },
    title: "DispatchOrder · ORD-1",
    subtitle: "当前状态：approved",
    payload: {
      view: "detail",
      entity_type: "DispatchOrder",
      primary_key_field: "order_id",
      primary_key: "ORD-1",
      fields: [{ name: "status", value: "approved", type: "str", masked: false, rls: false }],
      fsm: { status_field: "status", current: "approved", legal_next: ["cancelled"], transitions: { approved: ["cancelled"], cancelled: [] } },
      available_actions: [{ action: "DispatchOrder.cancel", style: "danger", requires_confirm: true, description: "取消发运" }],
    },
    interactions: [],
  };
  const entEl = renderCardElement(entCard, JSON.stringify(entCard));
  const dangerBtns = entEl.findAll((n) => n.tagName === "BUTTON" && n.className.includes("oo-btn-danger"));
  assert.equal(dangerBtns.length, 1);
  assert.match(dangerBtns[0].textContent, /⚠ DispatchOrder\.cancel/);

  const btnCard = entEl.findAll((n) => n.tagName === "BUTTON" && n.textContent === "卡片")[0];
  const btnJson = entEl.findAll((n) => n.tagName === "BUTTON" && n.textContent === "JSON")[0];
  assert.equal(btnCard.getAttribute("aria-pressed"), "true");
  assert.equal(btnJson.getAttribute("aria-pressed"), "false");
  btnJson.click();
  assert.equal(btnCard.getAttribute("aria-pressed"), "false");
  assert.equal(btnJson.getAttribute("aria-pressed"), "true");
  assert.ok(btnJson.className.includes("oo-btn-on"));
  assert.ok(!btnCard.className.includes("oo-btn-on"));

  // 3. Entity table card wrapped in .oo-table-wrap
  const tblCard = {
    schema: "oo.card/v1",
    card_type: "entity",
    card_id: "c_t",
    ontology: "coldchain_med",
    session_id: "m0_1",
    mode: "live",
    clock_now: "2026-12-16T23:45:00+08:00",
    actor: { actor_id: "human:sh_1", role: "WarehouseOperator", rls_tags: {} },
    title: "Lot 列表（1 条）",
    subtitle: "共 1 条记录",
    payload: { view: "table", entity_type: "Lot", columns: [{ name: "lot_id", masked: false }], rows: [{ lot_id: "LOT-1" }] },
    interactions: [],
  };
  const tblEl = renderCardElement(tblCard, JSON.stringify(tblCard));
  assert.equal(tblEl.findAll((n) => n.className === "oo-table-wrap").length, 1);

  // 4. Service dry_run diff has .oo-table-wrap + .oo-diff-arrow + diff_hash + empty string "(空)"
  const svcCard = {
    schema: "oo.card/v1",
    card_type: "service",
    card_id: "c_s",
    ontology: "coldchain_med",
    session_id: "m0_1",
    mode: "live",
    clock_now: "2026-12-16T23:45:00+08:00",
    actor: { actor_id: "human:sh_1", role: "WarehouseOperator", rls_tags: {} },
    title: "沙盘预览 · ColdService.dispatch",
    subtitle: "DRY_RUN",
    payload: {
      phase: "dry_run_preview",
      params: { order_id: "ORD-1" },
      params_hash: "sha256:aaaa",
      diff_hash: "sha256:bbbb",
      invariants_passed: true,
      diffs: [
        { entity_type: "Order", entity_id: "ORD-1", op: "UPDATE", changes: [{ field: "note", before: "", after: "ok", masked: false }] },
      ],
    },
    interactions: [],
  };
  const svcEl = renderCardElement(svcCard, JSON.stringify(svcCard));
  assert.equal(svcEl.findAll((n) => n.className === "oo-table-wrap").length, 1);
  assert.equal(svcEl.findAll((n) => n.className === "oo-diff-arrow" && n.textContent === "→").length, 1);
  assert.match(svcEl.allText(), /\(空\)/);
  assert.match(svcEl.allText(), /diff:sha256:bbbb/);

  // 5. Service rejected card renders rule rejection banner + audit run_id safely
  const rejCard = {
    schema: "oo.card/v1",
    card_type: "service",
    card_id: "c_rej",
    ontology: "coldchain_med",
    session_id: "m0_1",
    mode: "live",
    clock_now: "2026-12-16T23:45:00+08:00",
    actor: { actor_id: "human:sh_1", role: "WarehouseOperator", rls_tags: {} },
    title: "规则拦截 · ColdService.dispatch",
    subtitle: "REJECTED · INSUFFICIENT_STOCK · run_id=run_abc123",
    payload: {
      phase: "rejected",
      run_id: "run_abc123",
      params: { order_id: "ORD-1", boxes: 999 },
      invariants_passed: false,
      error: { code: "INSUFFICIENT_STOCK", message: "库存不足 <img src=x onerror=alert(1)>" },
    },
    interactions: [],
  };
  const rejEl = renderCardElement(rejCard, JSON.stringify(rejCard));
  assert.match(rejEl.allText(), /✗ 规则拦截/);
  assert.match(rejEl.allText(), /INSUFFICIENT_STOCK/);
  assert.match(rejEl.allText(), /run:run_abc123/);
});

test("dsh-openontology-m0 interactive editable parameter forms: phase=form, Service re-edit, Role shortcut & Entity action prefill", () => {
  const { loadedModule, getComposerValue } = createFakeDom();
  const { renderCardElement } = loadedModule.exports;

  // 1. Service card phase="form": renders inputs, validates required field, submits typed JSON params
  const formCard = {
    schema: "oo.card/v1",
    card_type: "service",
    card_id: "c_form",
    ontology: "hello_world",
    session_id: "m0_pub",
    mode: "sandbox",
    clock_now: "2026-12-17T06:55:00+08:00",
    actor: { actor_id: "ext:alice", role: "__public__", rls_tags: {} },
    title: "参数表单 · HelloService.greet",
    subtitle: "请填写受控参数后执行",
    payload: {
      phase: "form",
      target: { name: "HelloService.greet", kind: "service_op", readonly: true, description: "问候服务" },
      params: { name: "World" },
      input_schema: {
        type: "object",
        properties: { name: { type: "string", description: "访客姓名" } },
        required: ["name"],
      },
    },
    interactions: [],
  };
  const formEl = renderCardElement(formCard, JSON.stringify(formCard));
  const formNode = formEl.findAll((n) => n.tagName === "FORM")[0];
  assert.ok(formNode, "phase=form must render <form>");
  const nameInput = formEl.findAll((n) => n.tagName === "INPUT" && n.attributes["data-oo-field"] === "name")[0];
  assert.equal(nameInput.value, "World");

  // Blank required field shows inline error
  nameInput.value = "   ";
  for (const fn of (formNode._listeners.submit || [])) fn({ preventDefault() {} });
  const errNode = formEl.findAll((n) => n.className === "oo-form-err")[0];
  assert.match(errNode.textContent, /请填写必填参数：name/);

  // Modify parameter to "Alice" and submit -> fills composer with exact JSON params
  nameInput.value = "Alice";
  for (const fn of (formNode._listeners.submit || [])) fn({ preventDefault() {} });
  assert.equal(getComposerValue(), '请调用只读服务 HelloService.greet，参数：{"name":"Alice"}');

  // 2. Service readonly_result card -> click "✎ 修改参数重调" -> edit & submit!
  const roCard = {
    schema: "oo.card/v1",
    card_type: "service",
    card_id: "c_ro",
    ontology: "hello_world",
    session_id: "m0_pub",
    mode: "sandbox",
    clock_now: "2026-12-17T06:55:00+08:00",
    actor: { actor_id: "ext:alice", role: "__public__", rls_tags: {} },
    title: "只读查询 · HelloService.greet",
    subtitle: "零写事务 · 零账本写入",
    payload: {
      phase: "readonly_result",
      target: { name: "HelloService.greet", kind: "service_op", readonly: true },
      params: { name: "World" },
      input_schema: { type: "object", properties: { name: { type: "string" } }, required: ["name"] },
      return_value: "Hello, World!",
    },
    interactions: [],
  };
  const roEl = renderCardElement(roCard, JSON.stringify(roCard));
  const editBtn = roEl.findAll((n) => n.tagName === "BUTTON" && n.textContent.includes("修改参数重调"))[0];
  assert.ok(editBtn, "readonly_result card must provide 修改参数重调 button");
  editBtn.click();
  const inlineForm = roEl.findAll((n) => n.tagName === "FORM")[0];
  assert.ok(inlineForm, "clicking 修改参数重调 must open inline <form>");
  const inlineInput = inlineForm.findAll((n) => n.tagName === "INPUT" && n.attributes["data-oo-field"] === "name")[0];
  assert.equal(inlineInput.value, "World");
  inlineInput.value = "Bob";
  for (const fn of (inlineForm._listeners.submit || [])) fn({ preventDefault() {} });
  assert.equal(getComposerValue(), '请调用只读服务 HelloService.greet，参数：{"name":"Bob"}');

  // 3. Role card shortcut with input_schema opens inline form right inside the Role card & locks RLS fields
  const roleCard = {
    schema: "oo.card/v1",
    card_type: "role",
    card_id: "c_role_form",
    ontology: "hello_world",
    session_id: "m0_pub",
    mode: "sandbox",
    clock_now: "2026-12-17T06:55:00+08:00",
    actor: { actor_id: "ext:alice", role: "__public__", rls_tags: { region: "SH" } },
    title: "hello_world · 公开服务台",
    subtitle: "操作员：ext:alice",
    payload: {
      role: { name: "公开服务台", description: "公开面", sops: [] },
      inbox: { open_count: 0, in_progress_count: 0, items: [] },
      shortcuts: {
        readonly_ops: [{ service: "HelloService", operation: "greet", input_schema: { type: "object", properties: { region: { type: "string" }, name: { type: "string" } }, required: ["region", "name"] } }],
        write_ops: [],
      },
    },
    interactions: [],
  };
  const roleEl = renderCardElement(roleCard, JSON.stringify(roleCard));
  const scBtn = roleEl.findAll((n) => n.tagName === "BUTTON" && n.textContent.includes("HelloService.greet"))[0];
  scBtn.click();
  assert.equal(roleEl.findAll((n) => n.tagName === "FORM").length, 1);
  const lockedRegion = roleEl.findAll((n) => n.tagName === "INPUT" && n.attributes["data-oo-field"] === "region")[0];
  assert.equal(lockedRegion.value, "SH");
  assert.equal(lockedRegion.getAttribute("readonly"), "readonly");
});

test("dsh-openontology-m0 fills the DSH Web contenteditable composer (Lexical paste) from a card parameter form", () => {
  const { loadedModule, getComposerValue, getComposerMode, getPasteCount } = createFakeDom({ rich: true });
  const { renderCardElement } = loadedModule.exports;
  const roCard = {
    schema: "oo.card/v1",
    card_type: "service",
    card_id: "c_rich",
    ontology: "hello_world",
    session_id: "m0_rich",
    mode: "sandbox",
    clock_now: "2026-12-17T07:20:00+08:00",
    actor: { actor_id: "m0:HelloOperator", role: "HelloOperator", rls_tags: {} },
    title: "只读查询 · HelloService.greet",
    subtitle: "零写事务 · 零账本写入",
    payload: {
      phase: "readonly_result",
      target: { name: "HelloService.greet", kind: "service_op", readonly: true },
      params: { name: "World" },
      input_schema: { type: "object", properties: { name: { type: "string" } }, required: ["name"] },
      return_value: "Hello, World!",
    },
    interactions: [],
  };
  const el = renderCardElement(roCard, JSON.stringify(roCard));
  el.findAll((n) => n.tagName === "BUTTON" && n.textContent.includes("修改参数重调"))[0].click();
  const form = el.findAll((n) => n.tagName === "FORM")[0];
  const nameInput = form.findAll((n) => n.tagName === "INPUT" && n.attributes["data-oo-field"] === "name")[0];
  assert.equal(nameInput.value, "World");
  nameInput.value = "World123";
  for (const fn of (form._listeners.submit || [])) fn({ preventDefault() {} });
  assert.equal(getComposerMode(), "contenteditable");
  assert.equal(getComposerValue(), '请调用只读服务 HelloService.greet，参数：{"name":"World123"}');
  const submitBtn = form.findAll((n) => n.tagName === "BUTTON" && n.className.includes("oo-btn-primary"))[0];
  assert.equal(submitBtn.textContent, "已发送 ✓");
  // Re-submitting the identical instruction must not append a second copy.
  for (const fn of (form._listeners.submit || [])) fn({ preventDefault() {} });
  assert.equal(getComposerValue(), '请调用只读服务 HelloService.greet，参数：{"name":"World123"}');
  assert.equal(getPasteCount(), 1);
});

test("dsh-openontology-m0 card submit auto-sends the instruction through the composer Enter keymap (no double send)", async () => {
  const {
    loadedModule,
    getComposerValue,
    getPasteCount,
    getSentMessages,
  } = createFakeDom({ rich: true });
  const { renderCardElement } = loadedModule.exports;
  const roCard = {
    schema: "oo.card/v1",
    card_type: "service",
    card_id: "c_auto",
    ontology: "hello_world",
    session_id: "m0_auto",
    mode: "sandbox",
    clock_now: "2026-12-17T07:40:00+08:00",
    actor: { actor_id: "m0:HelloOperator", role: "HelloOperator", rls_tags: {} },
    title: "只读查询 · HelloService.greet",
    subtitle: "零写事务 · 零账本写入",
    payload: {
      phase: "readonly_result",
      target: { name: "HelloService.greet", kind: "service_op", readonly: true },
      params: { name: "World" },
      input_schema: { type: "object", properties: { name: { type: "string" } }, required: ["name"] },
      return_value: "Hello, World!",
    },
    interactions: [],
  };
  const el = renderCardElement(roCard, JSON.stringify(roCard));
  el.findAll((n) => n.tagName === "BUTTON" && n.textContent.includes("修改参数重调"))[0].click();
  const form = el.findAll((n) => n.tagName === "FORM")[0];
  const nameInput = form.findAll((n) => n.tagName === "INPUT" && n.attributes["data-oo-field"] === "name")[0];
  nameInput.value = "World111";
  for (const fn of (form._listeners.submit || [])) fn({ preventDefault() {} });
  // Filled synchronously, then submitted through the composer's Enter keymap.
  assert.equal(getComposerValue(), '请调用只读服务 HelloService.greet，参数：{"name":"World111"}');
  await new Promise((resolve) => setTimeout(resolve, 20));
  assert.deepEqual(getSentMessages(), ['请调用只读服务 HelloService.greet，参数：{"name":"World111"}']);
  assert.equal(getComposerValue(), "");
  // A rapid repeat click must not send the same instruction twice.
  for (const fn of (form._listeners.submit || [])) fn({ preventDefault() {} });
  await new Promise((resolve) => setTimeout(resolve, 20));
  assert.equal(getSentMessages().length, 1);
  assert.equal(getPasteCount(), 1);
});

test("dsh-openontology-m0 requires_confirm intents fill composer WITHOUT auto-sending Enter", async () => {
  const { loadedModule, getComposerValue, getSentMessages } = createFakeDom({ rich: true });
  const { renderCardElement } = loadedModule.exports;
  const roleCard = {
    schema: "oo.card/v1",
    card_type: "role",
    card_id: "c_req_conf",
    ontology: "coldchain_med",
    session_id: "m0_rc",
    mode: "live",
    clock_now: "2026-12-17T07:45:00+08:00",
    actor: { actor_id: "human:sh_1", role: "WarehouseOperator", rls_tags: {} },
    title: "WarehouseOperator · 上岗工作台",
    subtitle: "操作员：human:sh_1",
    payload: {
      role: { name: "WarehouseOperator", description: "库管", sops: [] },
      inbox: {
        open_count: 0,
        in_progress_count: 1,
        items: [
          {
            item_id: "WI-1",
            status: "IN_PROGRESS",
            summary: "处理订单",
            actions: [
              {
                id: "reject_WI-1",
                label: "驳回",
                style: "danger",
                fallback_prompt: "驳回待办 WI-1 并填写驳回原因",
                requires_confirm: true,
              },
            ],
          },
        ],
      },
      shortcuts: { write_ops: [], readonly_ops: [] },
    },
    interactions: [],
  };
  const el = renderCardElement(roleCard, JSON.stringify(roleCard));
  const rejectBtn = el.findAll((n) => n.tagName === "BUTTON" && n.textContent === "驳回")[0];
  rejectBtn.click();
  await new Promise((r) => setTimeout(r, 25));
  assert.equal(getComposerValue(), "驳回待办 WI-1 并填写驳回原因");
  assert.equal(getSentMessages().length, 0, "requires_confirm button must NOT auto-press Enter");
  assert.match(rejectBtn.textContent, /请补充后发送/);
});

test("dsh-openontology-m0 real-host polish: localized badges, __public__ label, schema-ordered params, and host code-block header hiding", () => {
  const { loadedModule } = createFakeDom();
  const { renderCardElement, processBlock, processed } = loadedModule.exports;

  const roCard = {
    schema: "oo.card/v1",
    card_type: "service",
    card_id: "c_polish",
    ontology: "quick_quote",
    session_id: "m0_pub",
    mode: "sandbox",
    clock_now: "2026-12-17T07:52:00+08:00",
    actor: { actor_id: "ext:guest", role: "__public__", rls_tags: {} },
    title: "只读查询 · QuoteService.calc_price",
    subtitle: "只读查询（不修改数据）",
    payload: {
      phase: "readonly_result",
      target: { name: "QuoteService.calc_price", kind: "service_op", readonly: true },
      // Deliberately out of schema order (qty before sku)
      params: { qty: 20, sku: "MED-88" },
      input_schema: {
        type: "object",
        properties: { sku: { type: "string" }, qty: { type: "integer" } },
        required: ["sku", "qty"],
      },
      return_value: { sku: "MED-88", qty: 20, unit_price: 120, total: 2400 },
    },
    interactions: [],
  };
  const el = renderCardElement(roCard, JSON.stringify(roCard));
  const subTxt = el.findAll((n) => n.className === "oo-subbar")[0].allText();
  const bodyTxt = el.findAll((n) => n.className === "oo-body")[0].allText();
  assert.match(subTxt, /公开服务台/);
  assert.doesNotMatch(subTxt, /__public__/);
  assert.match(bodyTxt, /只读结果/);
  assert.doesNotMatch(bodyTxt, /READONLY_RESULT/);

  // Param cards follow input_schema.properties order (sku before qty)
  const kvKeys = el.findAll((n) => n.className === "oo-kv-k").map((n) => n.textContent);
  assert.deepEqual(kvKeys.slice(0, 2), ["sku", "qty"]);

  // Host DSH code-block chrome ("代码块" header + scroller > pre) is hidden on mount and restored on cleanup
  const outer = { tagName: "DIV", children: [], style: {} };
  const header = { tagName: "DIV", textContent: "代码块", children: [{ tagName: "BUTTON" }], style: { display: "flex" }, parentNode: outer, querySelector: (s) => (s === "button" ? { tagName: "BUTTON" } : null) };
  const scroller = { tagName: "DIV", children: [], style: {}, parentNode: outer, insertBefore(child, ref) { child.parentNode = this; const i = this.children.indexOf(ref); if (i < 0) this.children.push(child); else this.children.splice(i, 0, child); } };
  const pre = { tagName: "PRE", children: [], style: { display: "" }, parentNode: scroller };
  scroller.children.push(pre);
  outer.children.push(header, scroller);

  processBlock(pre, { card: roCard, raw: JSON.stringify(roCard), tagged: true });
  assert.equal(pre.style.display, "none");
  assert.equal(header.style.display, "none", "DSH 代码块 header must be hidden while oo-card is mounted");
  const rec = processed.get(pre);
  assert.ok(rec);
  rec.cleanup();
  assert.equal(header.style.display, "flex", "DSH 代码块 header must be restored on cleanup");

  // A normal prose sibling paragraph must NEVER be hidden
  const proseOuter = { tagName: "DIV", children: [], style: {} };
  const prose = { tagName: "P", textContent: "本次只读调用的结果：MED-88 数量 20，总价 2400。", children: [], style: { display: "block" }, parentNode: proseOuter };
  const pre2 = { tagName: "PRE", children: [], style: { display: "" }, parentNode: proseOuter };
  proseOuter.insertBefore = (child, ref) => { child.parentNode = proseOuter; const i = proseOuter.children.indexOf(ref); if (i < 0) proseOuter.children.push(child); else proseOuter.children.splice(i, 0, child); };
  proseOuter.children.push(prose, pre2);
  processBlock(pre2, { card: roCard, raw: JSON.stringify(roCard), tagged: true });
  assert.equal(prose.style.display, "block", "Prose paragraph must never be mistaken for code-block chrome");
});

test("dsh-openontology-m0 cordis.patch.yml preset-oo-m0 is self-contained without requiring /oo-run", () => {
  const patchPath = path.resolve(__dirname, "../cordis.patch.yml");
  const patchText = fs.readFileSync(patchPath, "utf8");
  assert.match(patchText, /id:\s*oo-m0/);
  assert.match(patchText, /description:/);
  assert.match(patchText, /无需输入 \/oo-run/);
  assert.match(patchText, /surface="public"/);
  assert.match(patchText, /expected_params_hash/);
  assert.match(patchText, /expected_diff_hash/);
  assert.match(patchText, /form_only=True/);
  assert.match(patchText, /不要暴露内部工具名/);
  assert.doesNotMatch(patchText, /tool-fs|tool-bash|tool-terminal/);
});
