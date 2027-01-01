import assert from "node:assert/strict";
import test from "node:test";
import { buildSyncMessage, createM0CardController, extractToolPayload, formatActionLabel } from "../src/renderer.js";

class FakeNode {
  constructor(tag, doc) {
    this.tagName = String(tag).toUpperCase();
    this.ownerDocument = doc;
    this.children = [];
    this.parentNode = null;
    this.attributes = {};
    this.style = {};
    this.listeners = {};
    this.className = "";
    this._text = "";
    this.value = "";
    this.checked = false;
    this.disabled = false;
    this.readOnly = false;
    this.name = "";
    this.type = "";
    this.title = "";
    this.placeholder = "";
    this.classList = {
      add: (c) => {
        const set = new Set(this.className.split(/\s+/).filter(Boolean));
        set.add(c);
        this.className = [...set].join(" ");
      },
      remove: (c) => {
        const set = new Set(this.className.split(/\s+/).filter(Boolean));
        set.delete(c);
        this.className = [...set].join(" ");
      },
    };
  }

  get firstChild() {
    return this.children[0] || null;
  }

  get textContent() {
    if (this.children.length === 0) return this._text;
    return this._text + this.children.map((c) => c.textContent).join("");
  }

  set textContent(val) {
    this._text = String(val ?? "");
    this.children = [];
  }

  appendChild(child) {
    child.parentNode = this;
    this.children.push(child);
    return child;
  }

  append(...nodes) {
    for (const n of nodes) this.appendChild(n);
  }

  removeChild(child) {
    const idx = this.children.indexOf(child);
    if (idx >= 0) {
      this.children.splice(idx, 1);
      child.parentNode = null;
    }
    return child;
  }

  remove() {
    if (this.parentNode) this.parentNode.removeChild(this);
  }

  setAttribute(k, v) {
    this.attributes[k] = String(v);
  }

  getAttribute(k) {
    return this.attributes[k] ?? null;
  }

  addEventListener(type, fn) {
    if (!this.listeners[type]) this.listeners[type] = [];
    this.listeners[type].push(fn);
  }

  async dispatch(type, ev = {}) {
    ev.preventDefault = ev.preventDefault || (() => {});
    for (const fn of this.listeners[type] || []) {
      await fn(ev);
    }
  }

  querySelectorAll(selector) {
    const out = [];
    const match = (n) => {
      if (selector.startsWith(".")) {
        return n.className.split(/\s+/).includes(selector.slice(1));
      }
      if (selector.startsWith("[") && selector.endsWith("]")) {
        const inner = selector.slice(1, -1);
        const [k, v] = inner.split("=");
        if (v !== undefined) {
          return n.attributes[k] === v.replace(/^["']|["']$/g, "");
        }
        return k in n.attributes;
      }
      return n.tagName === selector.toUpperCase();
    };
    const walk = (node) => {
      for (const c of node.children) {
        if (match(c)) out.push(c);
        walk(c);
      }
    };
    walk(this);
    return out;
  }

  querySelector(selector) {
    return this.querySelectorAll(selector)[0] || null;
  }
}

function createFakeDoc() {
  const doc = {
    createElement(tag) {
      return new FakeNode(tag, doc);
    },
  };
  return { doc, root: doc.createElement("div") };
}

function wrapToolResult(data) {
  return {
    structuredContent: { ok: true, data },
    content: [{ type: "text", text: JSON.stringify({ ok: true, data }) }],
    isError: false,
  };
}

test("Service form card submits directly to call_readonly_service via callServerTool", async () => {
  const { doc, root } = createFakeDoc();
  const calls = [];
  const bridge = {
    canSendMessage: () => true,
    sendMessage: async () => {},
    callServerTool: async (req) => {
      calls.push(req);
      return wrapToolResult({
        card: {
          schema: "oo.card/v1",
          card_type: "service",
          card_id: "card_svc_res",
          ontology: "hello",
          session_id: "m0_1",
          mode: "live",
          clock_now: "2026-12-19T00:00:00Z",
          actor: { actor_id: "m0:public", role: "__public__", rls_tags: {} },
          title: "GreetingService.greet",
          payload: {
            phase: "readonly_result",
            target: { name: "GreetingService.greet", readonly: true },
            params: { name: "Alice" },
            return_value: "Hello, Alice!",
          },
          interactions: [],
        },
      });
    },
  };

  const ctrl = createM0CardController({ root, doc, bridge });
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "service",
        card_id: "card_svc_form",
        ontology: "hello",
        session_id: "m0_1",
        mode: "live",
        clock_now: "2026-12-19T00:00:00Z",
        actor: { actor_id: "m0:public", role: "__public__", rls_tags: {} },
        title: "GreetingService.greet",
        payload: {
          phase: "form",
          target: { name: "GreetingService.greet", readonly: true },
          input_schema: {
            type: "object",
            properties: { name: { type: "string" } },
            required: ["name"],
          },
          params: {},
        },
        interactions: [],
      },
    })
  );

  assert.match(root.textContent, /公开服务台/);
  const nameInput = root.querySelector('[data-oo-field="name"]');
  assert.ok(nameInput, "expected name field input");
  nameInput.value = "Alice";

  const form = root.querySelector("form");
  await form.dispatch("submit");

  assert.equal(calls.length, 1);
  assert.equal(calls[0].name, "call_readonly_service");
  assert.deepEqual(calls[0].arguments, {
    session_id: "m0_1",
    service: "GreetingService",
    operation: "greet",
    params: { name: "Alice" },
    form_only: false,
  });
  assert.match(root.textContent, /Hello, Alice!/);
  assert.equal(ctrl.state.history.length, 1);
});

test("Role card WorkItem reject validates inline reason and invokes work_items directly", async () => {
  const { doc, root } = createFakeDoc();
  const calls = [];
  const bridge = {
    canSendMessage: () => false,
    callServerTool: async (req) => {
      calls.push(req);
      return wrapToolResult({ status: "REJECTED" });
    },
  };

  const ctrl = createM0CardController({ root, doc, bridge });
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "role",
        card_id: "card_role_1",
        ontology: "retail",
        session_id: "m0_2",
        mode: "sandbox",
        clock_now: "2026-12-19T00:00:00Z",
        actor: { actor_id: "m0:mgr", role: "Manager", rls_tags: { region: "CN" } },
        title: "Manager 工作台",
        payload: {
          role: { description: "审批岗位", sops: [] },
          inbox: {
            open_count: 0,
            in_progress_count: 1,
            items: [
              {
                item_id: "wi_99",
                status: "IN_PROGRESS",
                summary: "大额折扣审批",
                actions: [
                  {
                    id: "reject_wi_99",
                    label: "驳回",
                    style: "danger",
                    requires_confirm: true,
                    execution: {
                      tool: "work_items",
                      params: { session_id: "m0_2", op: "reject", item_id: "wi_99" },
                    },
                  },
                ],
              },
            ],
          },
          shortcuts: { entities: ["Order"], write_ops: [], readonly_ops: [] },
        },
        interactions: [],
      },
    })
  );

  const rejectBtn = root.querySelectorAll("button").find((b) => b.textContent === "驳回");
  assert.ok(rejectBtn);
  await rejectBtn.dispatch("click");

  const confirmForm = root.querySelector(".oo-inline-confirm");
  assert.ok(confirmForm, "expected inline reject reason form");
  // Empty reason is rejected client-side
  await confirmForm.dispatch("submit");
  assert.equal(calls.length, 0);
  assert.match(confirmForm.textContent, /请填写退单原因/);

  const reasonInput = confirmForm.querySelector('[data-oo-reason="true"]');
  reasonInput.value = "超出季度预算上限";
  await confirmForm.dispatch("submit");

  assert.equal(calls.length, 1);
  assert.equal(calls[0].name, "work_items");
  assert.deepEqual(calls[0].arguments, {
    session_id: "m0_2",
    op: "reject",
    item_id: "wi_99",
    reason: "超出季度预算上限",
  });
});

test("Entity table row click drills down via query_objects and Service dry_run commits with hashes", async () => {
  const { doc, root } = createFakeDoc();
  const calls = [];
  const bridge = {
    canSendMessage: () => true,
    callServerTool: async (req) => {
      calls.push(req);
      if (req.name === "query_objects") {
        return wrapToolResult({
          card: {
            schema: "oo.card/v1",
            card_type: "service",
            card_id: "card_dry_1",
            ontology: "retail",
            session_id: "m0_3",
            mode: "live",
            clock_now: "2026-12-19T00:00:00Z",
            actor: { actor_id: "m0:ops", role: "Ops", rls_tags: {} },
            title: "Order.approve",
            payload: {
              phase: "dry_run_preview",
              invariants_passed: true,
              params_hash: "sha256:aaa",
              diff_hash: "sha256:bbb",
              diffs: [
                {
                  op: "UPDATE",
                  entity_type: "Order",
                  entity_id: "ORD-1",
                  changes: [{ field: "status", before: "PENDING", after: "APPROVED", masked: false }],
                },
              ],
            },
            interactions: [
              {
                id: "commit_dry_1",
                label: "确认提交执行",
                style: "primary",
                execution: {
                  tool: "invoke_action",
                  params: {
                    session_id: "m0_3",
                    action: "Order.approve",
                    params: { order_id: "ORD-1" },
                    expected_params_hash: "sha256:aaa",
                    expected_diff_hash: "sha256:bbb",
                  },
                },
              },
            ],
          },
        });
      }
      return wrapToolResult({
        card: {
          schema: "oo.card/v1",
          card_type: "service",
          card_id: "card_committed_1",
          ontology: "retail",
          session_id: "m0_3",
          mode: "live",
          clock_now: "2026-12-19T00:00:00Z",
          actor: { actor_id: "m0:ops", role: "Ops", rls_tags: {} },
          title: "Order.approve",
          payload: { phase: "committed", run_id: "run_1", invariants_passed: true },
          interactions: [],
        },
      });
    },
  };

  const ctrl = createM0CardController({ root, doc, bridge });
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "entity",
        card_id: "card_tbl_1",
        ontology: "retail",
        session_id: "m0_3",
        mode: "live",
        clock_now: "2026-12-19T00:00:00Z",
        actor: { actor_id: "m0:ops", role: "Ops", rls_tags: {} },
        title: "Order 列表",
        payload: {
          view: "table",
          entity_type: "Order",
          primary_key_field: "order_id",
          columns: [{ name: "order_id" }, { name: "status" }],
          rows: [{ order_id: "ORD-1", status: "PENDING" }],
        },
        interactions: [],
      },
    })
  );

  const row = root.querySelector(".oo-row-clickable");
  assert.ok(row);
  await row.dispatch("click");
  assert.equal(calls[0].name, "query_objects");
  assert.deepEqual(calls[0].arguments.where, { order_id: "ORD-1" });

  // Now commit from the dry_run_preview card
  const commitBtn = root.querySelectorAll("button").find((b) => b.textContent === "确认提交执行");
  assert.ok(commitBtn);
  await commitBtn.dispatch("click");

  assert.equal(calls[1].name, "invoke_action");
  assert.equal(calls[1].arguments.expected_params_hash, "sha256:aaa");
  assert.equal(calls[1].arguments.expected_diff_hash, "sha256:bbb");
  assert.match(root.textContent, /已提交生效/);
});

test("buildSyncMessage includes exact error code/message on rejected cards and UI uses Chinese labels", async () => {
  const rejectedCard = {
    schema: "oo.card/v1",
    card_type: "service",
    card_id: "card_rej_1",
    ontology: "facility_repair",
    session_id: "m0_9",
    mode: "sandbox",
    clock_now: "2026-12-19T00:00:00Z",
    actor: { actor_id: "m0:DispatcherRole", role: "DispatcherRole", rls_tags: {} },
    title: "规则拦截 · DispatchWorkOrder.start",
    payload: {
      phase: "rejected",
      target: { name: "DispatchWorkOrder.start", readonly: false },
      error: {
        code: "PERMISSION_DENIED",
        message: "WorkItem:WI-T-101 targets 'FieldTechnicianOrgan', not 'DispatcherRole'",
      },
    },
    interactions: [],
  };

  const msg = buildSyncMessage(rejectedCard);
  assert.match(msg, /被业务规则拦截/);
  assert.match(msg, /PERMISSION_DENIED/);
  assert.match(msg, /FieldTechnicianOrgan/);
  assert.doesNotMatch(msg, /操作完成/);

  assert.equal(
    formatActionLabel("RepairTicket.return_to_open", "退回待派：dispatched -> open，取消未完结派单"),
    "退回待派"
  );

  // Verify entity detail notice + sandbox_simulate_complete uses `resolution`
  const { doc, root } = createFakeDoc();
  const calls = [];
  const bridge = {
    canSendMessage: () => true,
    sendMessage: async () => {},
    callServerTool: async (req) => {
      calls.push(req);
      return wrapToolResult({ ok: true });
    },
  };
  const ctrl = createM0CardController({ root, doc, bridge });
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "entity",
        card_id: "card_wi_1",
        ontology: "facility_repair",
        session_id: "m0_9",
        mode: "sandbox",
        clock_now: "2026-12-19T00:00:00Z",
        actor: { actor_id: "m0:DispatcherRole", role: "DispatcherRole", rls_tags: {} },
        title: "DispatchWorkOrder · WI-T-101",
        payload: {
          view: "detail",
          entity_type: "DispatchWorkOrder",
          primary_key_field: "item_id",
          primary_key: "WI-T-101",
          notice: "当前协作待办已指派给「FieldTechnicianOrgan」处理",
          fields: [{ name: "status", value: "OPEN" }],
          available_actions: [],
        },
        interactions: [
          {
            id: "sim_complete_WI-T-101",
            label: "🧪 沙盘模拟「FieldTechnicianOrgan」回传完工",
            style: "primary",
            requires_confirm: true,
            execution: {
              tool: "work_items",
              params: { session_id: "m0_9", op: "sandbox_simulate_complete", item_id: "WI-T-101" },
            },
          },
        ],
      },
    })
  );

  assert.match(root.textContent, /业务单据/);
  assert.match(root.textContent, /沙盘模式/);
  assert.match(root.textContent, /当前协作待办已指派给「FieldTechnicianOrgan」处理/);

  const simBtn = root.querySelectorAll("button").find((b) => b.textContent.includes("沙盘模拟"));
  assert.ok(simBtn);
  await simBtn.dispatch("click");
  const form = root.querySelector(".oo-inline-confirm");
  assert.ok(form);
  form.querySelector('[data-oo-reason="true"]').value = "已更换压缩机密封圈";
  await form.dispatch("submit");

  assert.equal(calls.length, 1);
  assert.equal(calls[0].name, "work_items");
  assert.equal(calls[0].arguments.op, "sandbox_simulate_complete");
  assert.equal(calls[0].arguments.resolution, "已更换压缩机密封圈");
});

test("extractToolPayload parses error responses cleanly", () => {
  const parsed = extractToolPayload({
    structuredContent: { ok: false, error: "PERMISSION_DENIED", message: "无权操作" },
    isError: true,
  });
  assert.equal(parsed.ok, false);
  assert.deepEqual(parsed.error, { code: "PERMISSION_DENIED", message: "无权操作" });
});

test("M2 Ref dropdown (x-oo-options), auto-ID optional field, and Chinese enum choices render & submit cleanly", async () => {
  const { doc, root } = createFakeDoc();
  const calls = [];
  const bridge = {
    canSendMessage: () => true,
    callServerTool: async (req) => {
      calls.push(req);
      return wrapToolResult({ ok: true });
    },
  };

  const ctrl = createM0CardController({ root, doc, bridge });
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "service",
        card_id: "card_form_m2",
        ontology: "facility_repair",
        session_id: "m0_10",
        mode: "sandbox",
        clock_now: "2026-12-19T00:00:00Z",
        actor: { actor_id: "m0:DispatcherRole", role: "DispatcherRole", rls_tags: {} },
        title: "参数表单 · create_repair_ticket",
        payload: {
          phase: "form",
          target: { name: "create_repair_ticket", readonly: false, description: "受理新报修并创建待处理工单。" },
          input_schema: {
            type: "object",
            properties: {
              ticket_id: {
                type: "string",
                description: "工单编号",
                "x-oo-auto-generated": true,
                "x-oo-auto-prefix": "T",
              },
              unit_id: {
                type: "string",
                description: "所属单元",
                "x-oo-ref-entity": "AssetUnit",
                "x-oo-options": [
                  { value: "A-101", label: "A-101 · A栋 · 星辰咖啡" },
                  { value: "B-202", label: "B-202 · B栋 · 蓝海书店" },
                ],
              },
              description: { type: "string", description: "故障描述" },
              priority: { type: "string", description: "优先级", default: "normal", enum: ["low", "normal", "urgent"] },
            },
            required: ["unit_id", "description"],
          },
          params: {},
        },
        interactions: [],
      },
    })
  );

  const unitSelect = root.querySelector('[data-oo-field="unit_id"]');
  assert.equal(unitSelect.tagName, "SELECT");
  assert.match(unitSelect.textContent, /A-101 · A栋 · 星辰咖啡/);

  const prioSelect = root.querySelector('[data-oo-field="priority"]');
  assert.equal(prioSelect.tagName, "SELECT");
  assert.match(prioSelect.textContent, /紧急/);

  const ticketInput = root.querySelector('[data-oo-field="ticket_id"]');
  assert.match(ticketInput.placeholder, /留空则系统自动生成/);

  // Leave ticket_id blank, pick unit_id from dropdown, submit
  unitSelect.value = "A-101";
  prioSelect.value = "urgent";
  root.querySelector('[data-oo-field="description"]').value = "空调漏水";

  await root.querySelector("form").dispatch("submit");
  assert.equal(calls.length, 1);
  assert.equal(calls[0].name, "dry_run_action");
  assert.deepEqual(calls[0].arguments.params, {
    unit_id: "A-101",
    description: "空调漏水",
    priority: "urgent",
  });
});

test("R2-R9 UI upgrades: master-detail tabs, table search/sort/facets, Money/TS formatting, top confirm bar, collapsible advanced params", async () => {
  const { doc, root } = createFakeDoc();
  const calls = [];
  const bridge = {
    canSendMessage: () => true,
    callServerTool: async (req) => {
      calls.push(req);
      return wrapToolResult({ ok: true });
    },
  };
  const ctrl = createM0CardController({ root, doc, bridge });

  // 1. Entity detail card with master-detail related_tables, Money & ISO timestamp, and rls_scope hidden
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "entity",
        card_id: "card_md_1",
        ontology: "retail_o2c",
        session_id: "m0_20",
        mode: "sandbox",
        clock_now: "2026-12-19T10:00:00Z",
        actor: { actor_id: "m0:RetailStoreManager", role: "RetailStoreManager", rls_tags: {} },
        title: "SalesOrder · SO-1",
        payload: {
          view: "detail",
          entity_type: "SalesOrder",
          primary_key_field: "order_id",
          primary_key: "SO-1",
          fields: [
            { name: "order_id", label: "订单号", value: "SO-1" },
            { name: "customer_id", label: "客户", value: "CUST-1", display_value: "华润万家 (CUST-1)" },
            { name: "price", label: "金额", value: { amount: 128000, currency: "CNY" } },
            { name: "created_at", label: "创建时间", value: "2026-12-19T08:30:12.456789+00:00" },
            { name: "rls_scope", label: "rls_scope", value: "org=HQ" },
          ],
          available_actions: [],
          related_tables: [
            {
              entity_type: "Delivery",
              label: "发货单",
              primary_key_field: "delivery_id",
              columns: [{ name: "delivery_id", label: "发货单号" }, { name: "status", label: "状态" }],
              rows: [{ delivery_id: "DLV-1", status: "done" }],
              count: 1,
            },
            {
              entity_type: "Invoice",
              label: "发票",
              primary_key_field: "invoice_id",
              columns: [{ name: "invoice_id", label: "发票号" }],
              rows: [],
              count: 0,
            },
          ],
        },
        interactions: [],
      },
    })
  );

  assert.match(root.textContent, /¥128,000\.00/);
  const expectedLocalDt = new Date("2026-12-19T08:30:12.456789+00:00");
  const pad2 = (n) => String(n).padStart(2, "0");
  const expectedLocalTs = `${expectedLocalDt.getFullYear()}-${pad2(expectedLocalDt.getMonth() + 1)}-${pad2(expectedLocalDt.getDate())} ${pad2(expectedLocalDt.getHours())}:${pad2(expectedLocalDt.getMinutes())}`;
  assert.ok(root.textContent.includes(expectedLocalTs), `expected local timezone formatted timestamp ${expectedLocalTs}`);
  assert.match(root.textContent, /华润万家 \(CUST-1\)/);
  assert.doesNotMatch(root.querySelector(".oo-grid").textContent, /rls_scope/);
  assert.match(root.textContent, /发货单 \(1\)/);
  assert.match(root.textContent, /发票 \(0\)/);
  // Click child row drills down to Delivery detail
  const childRow = root.querySelector(".oo-tab-panel").querySelector(".oo-row-clickable");
  assert.ok(childRow);
  await childRow.dispatch("click");
  assert.equal(calls[0].name, "query_objects");
  assert.deepEqual(calls[0].arguments.where, { delivery_id: "DLV-1" });

  // 2. Table card with search, facet filter & sortable header
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "entity",
        card_id: "card_tbl_2",
        ontology: "retail_o2c",
        session_id: "m0_20",
        mode: "sandbox",
        clock_now: "2026-12-19T10:00:00Z",
        actor: { actor_id: "m0:RetailStoreManager", role: "RetailStoreManager", rls_tags: {} },
        title: "SalesOrder 列表（1 条）",
        payload: {
          view: "table",
          entity_type: "SalesOrder",
          primary_key_field: "order_id",
          applied_filters: {},
          search: "",
          order_by: [],
          filter_facets: [{ field: "status", label: "状态", values: ["draft", "confirmed"] }],
          ref_labels: { customer_id: { "CUST-1": "华润万家 (CUST-1)" } },
          columns: [
            { name: "order_id", label: "订单号", type: "str" },
            { name: "customer_id", label: "客户", type: "str" },
            { name: "amount_total", label: "总金额", type: "float" },
          ],
          rows: [{ order_id: "SO-1", customer_id: "CUST-1", amount_total: 128000 }],
          limit: 20,
          offset: 0,
          has_more: false,
        },
        interactions: [],
      },
    })
  );
  assert.match(root.textContent, /华润万家 \(CUST-1\)/);
  assert.match(root.textContent, /128,000\.00/);
  const searchInp = root.querySelector('[data-oo-table-search="true"]');
  assert.ok(searchInp);
  searchInp.value = "华润";
  await root.querySelector(".oo-toolbar").dispatch("submit");
  assert.equal(calls[1].arguments.search, "华润");
  assert.equal(calls[1].arguments.view_mode, "table");

  // 3. Dry-run preview renders top confirm bar BEFORE Diff table
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "service",
        card_id: "card_dry_top",
        ontology: "retail_o2c",
        session_id: "m0_20",
        mode: "sandbox",
        clock_now: "2026-12-19T10:00:00Z",
        actor: { actor_id: "m0:RetailStoreManager", role: "RetailStoreManager", rls_tags: {} },
        title: "沙盘预览 · create_order",
        payload: {
          phase: "dry_run_preview",
          target: { name: "create_order", readonly: false, description: "审批通过退货（超阈值退货必须已有审批卡）" },
          invariants_passed: true,
          diffs: [{ op: "CREATE", entity_type: "SalesOrder", entity_id: "O-001", changes: [{ field: "amount_total", after: 5000 }] }],
        },
        interactions: [{ id: "commit_1", label: "确认提交执行", style: "primary" }],
      },
    })
  );
  assert.ok(root.querySelector(".oo-confirm-bar"), "expected top confirm bar on dry_run_preview");
  assert.equal(root.querySelector(".oo-body").children[0].className, "oo-confirm-bar");

  // 4. Form collapses x-oo-advanced optional parameters
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "service",
        card_id: "card_adv_form",
        ontology: "facility_repair",
        session_id: "m0_20",
        mode: "sandbox",
        clock_now: "2026-12-19T10:00:00Z",
        actor: { actor_id: "m0:DispatcherRole", role: "DispatcherRole", rls_tags: {} },
        title: "参数表单 · RepairTicket.dispatch",
        payload: {
          phase: "form",
          target: { name: "RepairTicket.dispatch", readonly: false, description: "指派维修工" },
          input_schema: {
            type: "object",
            properties: {
              technician_name: { type: "string", description: "指派维修工" },
              work_item_id: { type: "string", description: "关联协作待办编号", "x-oo-advanced": true },
            },
            required: ["technician_name"],
          },
          params: {},
        },
        interactions: [],
      },
    })
  );
  const advToggle = root.querySelector(".oo-adv-toggle");
  assert.ok(advToggle, "expected collapsible advanced options toggle");
  assert.equal(root.querySelector(".oo-adv-grid").style.display, "none");
  await advToggle.dispatch("click");
  assert.equal(root.querySelector(".oo-adv-grid").style.display, "");
});

test("UI-01 polish: non-WorkItem cancel/confirm labels, committed top bar, Chinese subtitle & hidden payload", async () => {
  const { formatActionLabel, formatSubtitle } = await import("../src/renderer.js");
  assert.equal(formatActionLabel("SalesOrder.cancel", ""), "取消");
  assert.equal(formatActionLabel("SalesOrder.confirm", ""), "确认");
  assert.equal(formatActionLabel("WorkItem.cancel", ""), "取消待办");
  assert.equal(formatActionLabel("DispatchWorkOrder.cancel", ""), "取消待办");
  assert.equal(formatSubtitle("当前状态：draft"), "当前状态：草稿");
  assert.equal(formatSubtitle("当前状态：OPEN"), "当前状态：待处理");

  const { doc, root } = createFakeDoc();
  const ctrl = createM0CardController({ root, doc, bridge: { canSendMessage: () => false } });
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "service",
        card_id: "card_commit_top",
        ontology: "facility_repair",
        session_id: "m0_21",
        mode: "sandbox",
        clock_now: "2026-12-19T10:00:00Z",
        actor: { actor_id: "m0:DispatcherRole", role: "DispatcherRole", rls_tags: {} },
        title: "执行成功 · RepairTicket.dispatch",
        payload: {
          phase: "committed",
          run_id: "run_99",
          invariants_passed: true,
          diffs: [{ op: "UPDATE", entity_type: "RepairTicket", entity_id: "T-001", changes: [{ field: "status", before: "open", after: "dispatched" }] }],
        },
        interactions: [{ id: "view_after_T-001", label: "查看 RepairTicket (T-001) 详情", style: "primary" }],
      },
    })
  );
  assert.equal(root.querySelector(".oo-body").children[0].className, "oo-confirm-bar oo-confirm-ok");
  assert.match(root.querySelector(".oo-confirm-bar").textContent, /查看 RepairTicket \(T-001\) 详情/);

  // Entity detail hides raw payload JSON dict and localizes priority/status values
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "entity",
        card_id: "card_wi_clean",
        ontology: "facility_repair",
        session_id: "m0_21",
        mode: "sandbox",
        clock_now: "2026-12-19T10:00:00Z",
        actor: { actor_id: "m0:DispatcherRole", role: "DispatcherRole", rls_tags: {} },
        title: "DispatchWorkOrder · WI-1",
        subtitle: "当前状态：OPEN",
        payload: {
          view: "detail",
          entity_type: "DispatchWorkOrder",
          primary_key_field: "item_id",
          primary_key: "WI-1",
          fields: [
            { name: "item_id", label: "待办编号", value: "WI-1" },
            { name: "priority", label: "优先级", value: "urgent" },
            { name: "payload", label: "业务载荷", value: { ticket_id: "T-1", raw: "json" } },
          ],
          available_actions: [],
        },
        interactions: [],
      },
    })
  );
  assert.match(root.textContent, /当前状态：待处理/);
  assert.match(root.querySelector(".oo-grid").textContent, /紧急/);
  assert.doesNotMatch(root.querySelector(".oo-grid").textContent, /"ticket_id"/);
});

test("Multi-row list[Value] line-item editor with live subtotal & zero-extra-param direct dry_run", async () => {
  const { doc, root } = createFakeDoc();
  const calls = [];
  const bridge = {
    canSendMessage: () => false,
    callServerTool: async (req) => {
      calls.push(req);
      return wrapToolResult({ ok: true });
    },
  };
  const ctrl = createM0CardController({ root, doc, bridge });
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "service",
        card_id: "card_po_lines",
        ontology: "mfg_procurement",
        session_id: "m0_po",
        mode: "sandbox",
        clock_now: "2026-12-19T10:00:00Z",
        actor: { actor_id: "m0:Buyer", role: "Buyer", rls_tags: {} },
        title: "参数表单 · create_purchase_order",
        payload: {
          phase: "form",
          target: { name: "create_purchase_order", readonly: false, description: "创建多行明细采购单" },
          input_schema: {
            type: "object",
            $defs: {
              LineIn: {
                type: "object",
                properties: {
                  sku: { type: "string", description: "物料编码" },
                  quantity: { type: "integer", description: "采购数量" },
                  unit_price: { type: "number", description: "不含税单价（元）" },
                },
                required: ["sku", "quantity", "unit_price"],
              },
            },
            properties: {
              supplier_id: { type: "string", description: "供应商" },
              lines: { type: "array", description: "采购明细", items: { $ref: "#/$defs/LineIn" } },
            },
            required: ["supplier_id", "lines"],
          },
          params: {},
        },
        interactions: [],
      },
    })
  );

  assert.ok(root.querySelector('[data-oo-line-editor="lines"]'), "expected multi-row line editor");
  assert.doesNotMatch(root.textContent, /不含税单价（元 \*/);
  root.querySelector('[data-oo-field="supplier_id"]').value = "SUP-1";
  // Fill row 1
  const row1Sku = root.querySelector('[data-oo-sub-field="sku"]');
  const row1Qty = root.querySelector('[data-oo-sub-field="quantity"]');
  const row1Price = root.querySelector('[data-oo-sub-field="unit_price"]');
  row1Sku.value = "BOLT-01";
  row1Qty.value = "10";
  row1Price.value = "12.5";
  await row1Price.dispatch("input");
  assert.match(root.querySelector(".oo-line-summary").textContent, /¥125\.00/);

  // Add row 2
  await root.querySelector('[data-oo-add-line="lines"]').dispatch("click");
  const allSku = root.querySelectorAll('[data-oo-sub-field="sku"]');
  const allQty = root.querySelectorAll('[data-oo-sub-field="quantity"]');
  const allPrice = root.querySelectorAll('[data-oo-sub-field="unit_price"]');
  allSku[1].value = "BRG-02";
  allQty[1].value = "2";
  allPrice[1].value = "100";
  await allPrice[1].dispatch("input");
  assert.match(root.querySelector(".oo-line-summary").textContent, /¥325\.00/);

  await root.querySelector("form").dispatch("submit");
  assert.equal(calls.length, 1);
  assert.deepEqual(calls[0].arguments.params.lines, [
    { sku: "BOLT-01", quantity: 10, unit_price: 12.5 },
    { sku: "BRG-02", quantity: 2, unit_price: 100 },
  ]);

  // Zero-extra-param Entity action goes straight to dry_run_action without opening redundant form
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "entity",
        card_id: "card_po_approve",
        ontology: "mfg_procurement",
        session_id: "m0_po",
        mode: "sandbox",
        clock_now: "2026-12-19T10:00:00Z",
        actor: { actor_id: "m0:Director", role: "Director", rls_tags: {} },
        title: "PurchaseOrder · PO-1",
        payload: {
          view: "detail",
          entity_type: "PurchaseOrder",
          primary_key_field: "po_id",
          primary_key: "PO-1",
          fields: [{ name: "po_id", label: "单号", value: "PO-1" }],
          available_actions: [
            {
              action: "PurchaseOrder.approve",
              description: "审批通过",
              style: "primary",
              prefill: { po_id: "PO-1" },
              input_schema: { type: "object", properties: { po_id: { type: "string" } }, required: ["po_id"] },
            },
          ],
        },
        interactions: [],
      },
    })
  );
  const approveBtn = root.querySelectorAll("button").find((b) => b.textContent.includes("审批通过"));
  await approveBtn.dispatch("click");
  assert.equal(calls.length, 2);
  assert.equal(calls[1].name, "dry_run_action");
  assert.equal(calls[1].arguments.action, "PurchaseOrder.approve");
});

test("Real-user M2 UI fixes: generic WorkItem complete placeholder, Chinese entity/field labels & post-commit status", async () => {
  const { doc, root } = createFakeDoc();
  const bridge = {
    canSendMessage: () => false,
    callServerTool: async () => wrapToolResult({ ok: true }),
  };
  const ctrl = createM0CardController({ root, doc, bridge });

  // 1. Role card uses Chinese entity_labels and generic complete placeholder (ZERO hardcoded '维修说明')
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "role",
        card_id: "card_role_zh",
        ontology: "mfg_procurement",
        session_id: "m0_zh",
        mode: "live",
        clock_now: "2026-12-19T12:00:00Z",
        actor: { actor_id: "human:wang", role: "ProcurementDirector", rls_tags: {} },
        title: "ProcurementDirector · 上岗工作台",
        payload: {
          role: { name: "ProcurementDirector", sops: [] },
          inbox: {
            open_count: 0,
            in_progress_count: 1,
            items: [
              {
                item_id: "WI-1",
                status: "IN_PROGRESS",
                summary: "审批 PO-2026-004",
                actions: [
                  {
                    id: "complete_WI-1",
                    label: "标记完成",
                    style: "primary",
                    execution: { tool: "work_items", params: { session_id: "m0_zh", op: "complete", item_id: "WI-1" } },
                  },
                ],
              },
            ],
          },
          shortcuts: {
            write_ops: [],
            readonly_ops: [],
            entities: ["PurchaseOrder", "WorkItem"],
            entity_labels: { PurchaseOrder: "采购订单", WorkItem: "协作待办" },
          },
        },
        interactions: [],
      },
    })
  );
  const allBtns = root.querySelectorAll("button").map((b) => b.textContent);
  assert.ok(allBtns.some((t) => t.includes("采购订单")));
  assert.ok(allBtns.some((t) => t.includes("协作待办")));
  const compBtn = root.querySelectorAll("button").find((b) => b.textContent === "标记完成");
  await compBtn.dispatch("click");
  const inp = root.querySelector('[data-oo-reason="true"]');
  assert.ok(inp);
  assert.doesNotMatch(inp.placeholder, /维修说明/);
  assert.match(inp.placeholder, /完成说明/);

  // 2. Committed Service card shows Chinese entity/field diff labels & Post-Commit COMPLETED dispatch status
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "service",
        card_id: "card_svc_zh",
        ontology: "mfg_procurement",
        session_id: "m0_zh",
        mode: "live",
        clock_now: "2026-12-19T12:00:00Z",
        actor: { actor_id: "human:wang", role: "ProcurementDirector", rls_tags: {} },
        title: "执行成功 · Order.approve",
        payload: {
          phase: "committed",
          target: { name: "Order.approve", kind: "entity_action", readonly: false, description: "审批通过" },
          params: {},
          diffs: [
            {
              entity_type: "Order",
              entity_label: "采购订单",
              entity_id: "PO-2026-004",
              op: "UPDATE",
              changes: [{ field: "status", label: "订单状态", before: "draft", after: "approved", masked: false }],
            },
          ],
          dispatched: [
            {
              item_id: "WI-ERP-PO-2026-004",
              to_target: "ErpOut",
              work_item_status: "COMPLETED",
              resolution: "已回写 ERP-004",
            },
          ],
        },
        interactions: [],
      },
    })
  );
  const html = root.textContent;
  assert.match(html, /采购订单 · PO-2026-004/);
  assert.match(html, /订单状态/);
  assert.match(html, /已完成/);
  assert.match(html, /已回写 ERP-004/);
});

test("Three-industry UI fixes: integer total_qty, public portal isolation, list[Value] table, no retry on committed, no double-dash prefix", async () => {
  const { doc, root } = createFakeDoc();
  const bridge = {
    canSendMessage: () => false,
    callServerTool: async () => wrapToolResult({ ok: true }),
  };
  const ctrl = createM0CardController({ root, doc, bridge });

  // 1. total_qty formats as integer '50' (NOT '50.00'), custom state_labels applied
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "entity",
        card_id: "card_med_1",
        ontology: "medical_consumables",
        session_id: "m0_med",
        mode: "live",
        clock_now: "2026-12-19T12:00:00Z",
        actor: { actor_id: "human:spd", role: "SpdCoordinator", rls_tags: {} },
        title: "临床科室请领单 · REQ-1",
        payload: {
          view: "detail",
          entity_type: "ClinicRequisition",
          primary_key_field: "req_id",
          primary_key: "REQ-1",
          state_labels: { dispatched: "已配发出库" },
          fields: [
            { name: "total_qty", label: "请领总数量", value: 50 },
            { name: "status", label: "状态", value: "dispatched" },
          ],
          available_actions: [],
        },
        interactions: [],
      },
    })
  );
  assert.doesNotMatch(root.textContent, /50\.00/);
  assert.match(root.textContent, /已配发出库/);

  // 2. Committed card hides '修改参数重试' & places post-commit dispatch ABOVE diffs
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "service",
        card_id: "card_com_1",
        ontology: "saas_billing",
        session_id: "m0_saas",
        mode: "live",
        clock_now: "2026-12-19T12:00:00Z",
        actor: { actor_id: "human:bm", role: "BillingSpecialist", rls_tags: {} },
        title: "执行成功 · BillingService.upgrade",
        payload: {
          phase: "committed",
          target: { name: "BillingService.upgrade", kind: "service_op", readonly: false, description: "升配" },
          params: { sub_id: "SUB-1" },
          diffs: [{ entity_type: "Invoice", entity_label: "计费账单", entity_id: "INV-1", op: "CREATE", changes: [{ field: "amount", label: "金额", before: null, after: 100 }] }],
          dispatched: [{ item_id: "WI-PAY-1", to_target: "PayApi", work_item_status: "COMPLETED" }],
        },
        interactions: [],
      },
    })
  );
  assert.doesNotMatch(root.textContent, /修改参数重试/);
  assert.ok(root.textContent.indexOf("自动派发与下游执行状态") < root.textContent.indexOf("变动明细"));

  // 3. Public portal hides internal session switcher, inbox, raw JSON toggle & renders list[Value] as table!
  ctrl.applyToolResult(
    wrapToolResult({
      sessions: [
        { session_id: "s1", ontology: "saas_billing", role: "FinanceManager", mode: "live" },
        { session_id: "s2", ontology: "saas_billing", role: "__public__", mode: "live" },
      ],
      card: {
        schema: "oo.card/v1",
        card_type: "service",
        card_id: "card_pub_list",
        ontology: "saas_billing",
        session_id: "s2",
        mode: "live",
        clock_now: "2026-12-19T12:00:00Z",
        actor: { actor_id: "external:visitor", role: "__public__", rls_tags: {} },
        title: "只读查询 · PublicBillingPortal.list_invoice_briefs",
        payload: {
          phase: "readonly_result",
          target: { name: "PublicBillingPortal.list_invoice_briefs", kind: "service_op", readonly: true, description: "查账单" },
          params: { tenant_id: "TNT-ACME" },
          state_labels: { paid: "已付款", payment_failed: "扣款失败" },
          return_field_labels: { inv_id: "账单编号", status: "账单状态", amount: "应付金额（元）" },
          return_value: [
            { inv_id: "INV-1", status: "paid", amount: 3597 },
            { inv_id: "INV-2", status: "payment_failed", amount: 5702 },
          ],
          diffs: [],
          dispatched: [],
        },
        interactions: [],
      },
    })
  );
  assert.doesNotMatch(root.textContent, /活跃业务会话/);
  assert.doesNotMatch(root.textContent, /原始数据/);
  assert.match(root.textContent, /账单编号/);
  assert.match(root.textContent, /3,597\.00/);
  assert.match(root.textContent, /扣款失败/);
  assert.ok(root.querySelector(".oo-table"));

  // 4. Form auto-prefix ending with '-' does NOT produce double-dash '--001'
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "service",
        card_id: "card_pfx",
        ontology: "saas_billing",
        session_id: "m0_saas",
        mode: "live",
        clock_now: "2026-12-19T12:00:00Z",
        actor: { actor_id: "human:bm", role: "BillingSpecialist", rls_tags: {} },
        title: "参数表单 · create_invoice",
        payload: {
          phase: "form",
          target: { name: "create_invoice", kind: "service_op", readonly: false, description: "新建账单" },
          params: {},
          input_schema: {
            type: "object",
            properties: {
              inv_id: { type: "string", description: "账单号", "x-oo-auto-generated": true, "x-oo-auto-prefix": "INV-{YYYY}{MM}-" },
            },
            required: [],
          },
        },
        interactions: [],
      },
    })
  );
  const invInp = root.querySelector('[data-oo-field="inv_id"]');
  assert.ok(invInp);
  assert.doesNotMatch(invInp.placeholder, /--001/);
  assert.match(invInp.placeholder, /INV-202601-001/);
});

test("4th Card (mailbox) renders ontology-unaware inbox/history tabs and submits structured A2A receipt schema", async () => {
  const { doc, root } = createFakeDoc();
  const calls = [];
  const bridge = {
    canSendMessage: () => false,
    callServerTool: async (req) => {
      calls.push(req);
      return wrapToolResult({ ok: true });
    },
  };
  const ctrl = createM0CardController({ root, doc, bridge });
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "mailbox",
        card_id: "card_mb_1",
        ontology: "facility_repair",
        session_id: "m0_mb",
        mode: "live",
        clock_now: "2026-12-21T06:00:00Z",
        actor: { actor_id: "tech:wang", role: "FieldTechnicianOrgan", rls_tags: {} },
        title: "外勤维修工终端 · 任务收件箱",
        subtitle: "经办人：tech:wang",
        payload: {
          ontology_aware: false,
          target: { name: "FieldTechnicianOrgan", display_name: "外勤维修工终端", trust: "organ", description: "自有外勤移动终端" },
          field_labels: { ticket_id: "工单编号", unit_code: "单元编号" },
          inbox: {
            open_count: 0,
            in_progress_count: 1,
            items: [
              {
                item_id: "WI-FAC-01",
                from_role: "DispatcherRole",
                claimed_by: "tech:wang",
                status: "IN_PROGRESS",
                summary: "A栋 A-101 空调漏水抢修",
                payload: { ticket_id: "RT-001", unit_code: "A-101" },
                result_schema: {
                  type: "object",
                  properties: {
                    technician_note: { type: "string", description: "维修说明" },
                    parts_replaced: { type: "string", description: "更换配件", default: "" },
                  },
                  required: ["technician_note"],
                },
                actions: [
                  {
                    id: "mb_complete_WI-FAC-01",
                    label: "提交完工回执",
                    style: "primary",
                    execution: { tool: "work_items", params: { session_id: "m0_mb", op: "complete", item_id: "WI-FAC-01" } },
                  },
                ],
              },
            ],
          },
          history: {
            count: 1,
            items: [
              {
                item_id: "WI-FAC-00",
                from_role: "DispatcherRole",
                status: "COMPLETED",
                summary: "B栋照明检修",
                resolution: "已更换镇流器",
                result_payload: { technician_note: "已更换镇流器" },
              },
            ],
          },
        },
        interactions: [],
      },
    })
  );

  assert.match(root.textContent, /任务收件箱/);
  assert.match(root.textContent, /外勤维修工终端 · 任务收件箱/);
  assert.match(root.textContent, /外部协同终端/);
  assert.doesNotMatch(root.textContent, /无本体耦合/);
  assert.match(root.textContent, /我的已办（1）/);
  assert.doesNotMatch(root.textContent, /业务对象快查/);

  // Open structured receipt form and verify required field validation + structured submission
  const completeBtn = root.querySelectorAll("button").find((b) => b.textContent.includes("提交完工回执"));
  assert.ok(completeBtn);
  await completeBtn.dispatch("click");
  const noteInput = root.querySelector('[data-oo-result-field="technician_note"]');
  const partsInput = root.querySelector('[data-oo-result-field="parts_replaced"]');
  assert.ok(noteInput && partsInput);
  noteInput.value = "更换冷凝管接头并试机正常";
  partsInput.value = "PVC接头x1";
  await root.querySelector(".oo-inline-confirm").dispatch("submit");
  assert.equal(calls.length, 1);
  assert.equal(calls[0].name, "work_items");
  assert.equal(calls[0].arguments.op, "complete");
  assert.deepEqual(calls[0].arguments.result_payload, {
    technician_note: "更换冷凝管接头并试机正常",
    parts_replaced: "PVC接头x1",
  });
});


test("Usability GAN R1 ratchets: direct safe submit, receipt prefill, breadcrumbs, tab memory, collapsed SOPs & mailbox grouping", async () => {
  const { doc, root } = createFakeDoc();
  const calls = [];
  const bridge = {
    canSendMessage: () => false,
    callServerTool: async (req) => {
      calls.push(req);
      if (req.name === "dry_run_action" && req.arguments.action === "RepairTicket.resolve") {
        return wrapToolResult({
          card: {
            schema: "oo.card/v1",
            card_type: "service",
            card_id: "card_dry_res",
            ontology: "facility_repair",
            session_id: "m0_u",
            mode: "live",
            clock_now: "2026-12-21T08:00:00Z",
            actor: { actor_id: "human:liuyifei", display_name: "刘亦菲", role: "DispatcherRole", rls_tags: {} },
            title: "变更预演 · 完工",
            payload: { phase: "dry_run_preview", target: { name: "RepairTicket.resolve" }, params: req.arguments.params },
            interactions: [
              {
                id: "commit_RepairTicket.resolve",
                label: "确认提交执行",
                style: "primary",
                execution: {
                  tool: "invoke_action",
                  params: {
                    session_id: "m0_u",
                    action: "RepairTicket.resolve",
                    params: req.arguments.params,
                    expected_params_hash: "sha256:aaa",
                    expected_diff_hash: "sha256:bbb",
                  },
                },
              },
            ],
          },
        });
      }
      if (req.name === "invoke_action" && req.arguments.action === "RepairTicket.resolve") {
        return wrapToolResult({
          card: {
            schema: "oo.card/v1",
            card_type: "service",
            card_id: "card_commit_res",
            ontology: "facility_repair",
            session_id: "m0_u",
            mode: "live",
            clock_now: "2026-12-21T08:00:01Z",
            actor: { actor_id: "human:liuyifei", display_name: "刘亦菲", role: "DispatcherRole", rls_tags: {} },
            title: "执行成功 · 完工",
            payload: { phase: "committed", target: { name: "RepairTicket.resolve" }, params: req.arguments.params },
            interactions: [
              {
                id: "view_after_RepairTicket_T-103",
                label: "查看 报修工单 (T-103) 详情",
                style: "primary",
                execution: {
                  tool: "query_objects",
                  params: { session_id: "m0_u", entity: "RepairTicket", where: { ticket_id: "T-103" } },
                },
              },
            ],
          },
        });
      }
      if (req.name === "query_objects" && req.arguments.entity === "RepairTicket") {
        return wrapToolResult({
          card: {
            schema: "oo.card/v1",
            card_type: "entity",
            card_id: "card_ent_t103_resolved",
            ontology: "facility_repair",
            session_id: "m0_u",
            mode: "live",
            clock_now: "2026-12-21T08:00:02Z",
            actor: { actor_id: "human:liuyifei", display_name: "刘亦菲", role: "DispatcherRole", rls_tags: {} },
            title: "报修工单 · T-103",
            payload: {
              view: "detail",
              ontology_label: "园区设施报修",
              entity_type: "RepairTicket",
              primary_key_field: "ticket_id",
              primary_key: "T-103",
              state_labels: { resolved: "已完工" },
              fields: [{ name: "status", label: "工单状态", value: "resolved" }],
              available_actions: [],
            },
            interactions: [],
          },
        });
      }
      if (req.name === "query_objects" && req.arguments.entity === "Invoice") {
        return wrapToolResult({
          card: {
            schema: "oo.card/v1",
            card_type: "entity",
            card_id: "card_inv_1",
            ontology: "retail_o2c",
            session_id: "m0_r",
            mode: "sandbox",
            clock_now: "2026-12-21T08:00:03Z",
            actor: { actor_id: "m0:mgr", role: "RetailStoreManager", rls_tags: {} },
            title: "发票 · INV-001",
            payload: { view: "detail", entity_type: "Invoice", primary_key_field: "invoice_id", primary_key: "INV-001", fields: [] },
            interactions: [],
          },
        });
      }
      return wrapToolResult({});
    },
  };

  const ctrl = createM0CardController({ root, doc, bridge });

  // 1. Entity detail with work_item_receipts auto-prefills RepairTicket.resolve & 1-click direct submit commits + refreshes!
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "entity",
        card_id: "card_ent_t103",
        ontology: "facility_repair",
        session_id: "m0_u",
        mode: "live",
        clock_now: "2026-12-21T08:00:00Z",
        actor: { actor_id: "human:liuyifei", display_name: "刘亦菲", role: "DispatcherRole", rls_tags: {} },
        title: "报修工单 · T-103",
        payload: {
          view: "detail",
          ontology_label: "园区设施报修",
          role_labels: { DispatcherRole: "物业调度员" },
          entity_type: "RepairTicket",
          primary_key_field: "ticket_id",
          primary_key: "T-103",
          fsm: { current: "dispatched", legal_next: ["resolved"], transitions: { dispatched: ["resolved"], resolved: ["closed"] } },
          work_item_receipts: [
            {
              item_id: "WI-T-103",
              status: "COMPLETED",
              claimed_by_label: "张三",
              fields: [
                { key: "technician_note", label: "维修说明", value: "已疏通管道" },
                { key: "parts_replaced", label: "更换配件", value: "密封垫圈2个" },
              ],
            },
          ],
          fields: [
            { name: "priority", label: "优先级", value: "urgent" },
            { name: "status", label: "工单状态", value: "dispatched" },
          ],
          available_actions: [
            {
              action: "RepairTicket.resolve",
              description: "完工：提交维修说明",
              style: "primary",
              prefill: { ticket_id: "T-103" },
              suggested_params: { technician_note: "已疏通管道（更换配件：密封垫圈2个）" },
              input_schema: {
                type: "object",
                properties: {
                  ticket_id: { type: "string", description: "工单编号" },
                  technician_note: { type: "string", description: "维修说明" },
                },
                required: ["ticket_id", "technician_note"],
              },
            },
          ],
        },
        interactions: [],
      },
    })
  );

  // Operator chip + receipt callout + semantic pills rendered
  assert.match(root.textContent, /👤 刘亦菲/);
  assert.match(root.textContent, /最新协作回执（张三/);
  assert.match(root.textContent, /密封垫圈2个/);
  assert.ok(root.querySelector(".oo-pill-danger"), "expected semantic danger pill for urgent priority");

  // Click 完工 opens form pre-filled with technician receipt
  const resolveBtn = root.querySelectorAll("button").find((b) => b.textContent.includes("完工"));
  assert.ok(resolveBtn);
  await resolveBtn.dispatch("click");
  const noteInput = root.querySelector('[data-oo-field="technician_note"]');
  assert.equal(noteInput.value, "已疏通管道（更换配件：密封垫圈2个）");
  assert.equal(noteInput.readOnly, false, "suggested_params must remain editable");

  // Direct submit runs safe 2-step dry_run -> invoke_action -> auto-refresh entity detail + green toast
  await root.querySelector("form").dispatch("submit");
  assert.deepEqual(
    calls.map((c) => c.name),
    ["dry_run_action", "invoke_action", "query_objects"]
  );
  assert.equal(calls[1].arguments.expected_params_hash, "sha256:aaa");
  assert.equal(calls[1].arguments.expected_diff_hash, "sha256:bbb");
  assert.match(root.textContent, /已提交生效/);
  assert.match(root.textContent, /查看变更明细/);
  assert.match(root.textContent, /已完工/);

  // 2. Role card collapses SOPs by default, hides redundant 返回工作台 on home, and allows dismissing replies
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "role",
        card_id: "card_role_u",
        ontology: "facility_repair",
        session_id: "m0_u",
        mode: "live",
        clock_now: "2026-12-21T08:00:00Z",
        actor: { actor_id: "human:liuyifei", display_name: "刘亦菲", role: "DispatcherRole", rls_tags: {} },
        title: "物业调度员 · 上岗工作台",
        payload: {
          ontology_label: "园区设施报修",
          role_labels: { DispatcherRole: "物业调度员", FieldTechnicianOrgan: "外勤维修班组" },
          role: { sops: [{ name: "sop_1", trigger: "报修规范", instructions: "长篇大论操作指引文本" }] },
          pending_summary: [{ entity: "RepairTicket", entity_label: "报修工单", status: "open", count: 2 }],
          inbox: { open_count: 0, in_progress_count: 0, items: [] },
          replies: [
            {
              item_id: "WI-99",
              to_target: "FieldTechnicianOrgan",
              to_target_label: "外勤维修班组",
              status: "COMPLETED",
              result_payload: { technician_note: "已修好", parts_replaced: "滤网1个" },
              result_field_labels: { technician_note: "维修说明", parts_replaced: "更换配件" },
              actions: [],
            },
          ],
          shortcuts: { entities: ["RepairTicket"], entity_labels: { RepairTicket: "报修工单" }, entity_counts: { RepairTicket: 3 }, write_ops: [], readonly_ops: [] },
        },
        interactions: [],
      },
    })
  );
  assert.equal(root.querySelector(".oo-collapse-body").style.display, "none", "SOPs must be collapsed by default");
  assert.ok(!root.querySelectorAll("button").some((b) => b.textContent.includes("返回工作台")), "Role home must not show redundant 返回工作台");
  assert.match(root.textContent, /待处理报修工单：2 条/);
  assert.match(root.textContent, /维修说明：已修好/);
  assert.match(root.textContent, /更换配件：滤网1个/);
  const ackBtn = root.querySelectorAll("button").find((b) => b.textContent.includes("已知悉"));
  assert.ok(ackBtn);
  await ackBtn.dispatch("click");
  assert.doesNotMatch(root.querySelector(".oo-body").textContent, /WI-99/);

  // 3. Master-detail tab selection is remembered across drill-down & ← 返回, and breadcrumbs render
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "entity",
        card_id: "card_so_1",
        ontology: "retail_o2c",
        session_id: "m0_r",
        mode: "sandbox",
        clock_now: "2026-12-21T08:00:00Z",
        actor: { actor_id: "m0:mgr", role: "RetailStoreManager", rls_tags: {} },
        title: "销售订单 · SO-2026-001",
        payload: {
          view: "detail",
          entity_type: "SalesOrder",
          primary_key_field: "order_id",
          primary_key: "SO-2026-001",
          fields: [],
          related_tables: [
            { entity_type: "Delivery", label: "发货单", primary_key_field: "delivery_id", count: 1, columns: [{ name: "delivery_id" }], rows: [{ delivery_id: "DLV-1" }] },
            { entity_type: "Invoice", label: "发票", primary_key_field: "invoice_id", count: 1, columns: [{ name: "invoice_id" }], rows: [{ invoice_id: "INV-001" }] },
          ],
        },
        interactions: [],
      },
    })
  );
  const invTab = root.querySelectorAll(".oo-tab").find((b) => b.textContent.includes("发票"));
  assert.ok(invTab, "Chinese fallback entity label 发票 should be used");
  await invTab.dispatch("click");
  const invRow = root.querySelector(".oo-tab-panel").querySelector(".oo-row-clickable");
  await invRow.dispatch("click");
  assert.ok(root.querySelector(".oo-breadcrumbs"), "Breadcrumbs must appear on nested drill-down");
  const backBtn = root.querySelectorAll("button").find((b) => b.textContent === "← 返回");
  await backBtn.dispatch("click");
  const activeTabAfterBack = root.querySelector(".oo-tab-active");
  assert.match(activeTabAfterBack.textContent, /发票/, "Selected child tab must be restored after ← 返回");

  // 4. Mailbox collapses colleagues' dedicated tasks & surfaces urgent tasks cleanly
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "mailbox",
        card_id: "card_mb_grp",
        ontology: "facility_repair",
        session_id: "m0_mb2",
        mode: "live",
        clock_now: "2026-12-21T08:00:00Z",
        actor: { actor_id: "organ:zhangsan", display_name: "张三", role: "FieldTechnicianOrgan", rls_tags: {} },
        title: "外勤维修工 · 任务收件箱",
        payload: {
          target: { name: "FieldTechnicianOrgan", trust: "organ" },
          inbox: {
            open_count: 2,
            in_progress_count: 0,
            items: [
              { item_id: "WI-MINE", bucket: "mine", urgent: true, status: "OPEN", from_role: "DispatcherRole", from_role_label: "物业调度员", summary: "紧急修管道", actions: [] },
              { item_id: "WI-LISI", bucket: "others", urgent: false, status: "OPEN", from_role: "DispatcherRole", from_role_label: "物业调度员", assignee_actor_id: "organ:lisi", assignee_label: "李四", summary: "李四的灯", actions: [] },
            ],
          },
          history: { count: 0, items: [] },
        },
        interactions: [],
      },
    })
  );
  assert.match(root.textContent, /🔥 紧急/);
  assert.match(root.textContent, /同事已指派\/处理中的任务（1）/);
  assert.equal(root.querySelector(".oo-collapse-body").style.display, "none", "Colleagues' tasks must be collapsed by default");
});


test("Usability GAN R2 ratchets: navigation stack hygiene, textarea for long notes, Money alias dedupe & status pill distinction", async () => {
  const { doc, root } = createFakeDoc();
  const bridge = { canSendMessage: () => false, callServerTool: async () => wrapToolResult({}) };
  const ctrl = createM0CardController({ root, doc, bridge });

  const makeTableCard = (cid, searchVal, rows) =>
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "entity",
        card_id: cid,
        ontology: "retail_o2c",
        session_id: "m0_r",
        mode: "sandbox",
        clock_now: "2026-12-21T08:00:00Z",
        actor: { actor_id: "m0:RetailStoreManager", role: "RetailStoreManager", rls_tags: {} },
        title: "销售订单列表",
        payload: {
          view: "table",
          entity_type: "SalesOrder",
          primary_key_field: "order_id",
          search: searchVal,
          columns: [
            { name: "order_id", label: "订单编号" },
            { name: "status", label: "状态" },
            { name: "amount_total", label: "订单总额" },
            { name: "price", label: "金额" },
          ],
          rows,
        },
        interactions: [],
      },
    });

  // 1. Role home -> SalesOrder table -> search -> filter -> sort must NOT bloat history stack
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "role",
        card_id: "card_home_r",
        ontology: "retail_o2c",
        session_id: "m0_r",
        mode: "sandbox",
        clock_now: "2026-12-21T08:00:00Z",
        actor: { actor_id: "m0:RetailStoreManager", role: "RetailStoreManager", rls_tags: {} },
        title: "门店店长 · 上岗工作台",
        payload: { role: { sops: [] }, inbox: { items: [] }, shortcuts: { entities: [], write_ops: [], readonly_ops: [] } },
        interactions: [],
      },
    })
  );
  ctrl.applyToolResult(
    makeTableCard("tbl_1", "", [
      { order_id: "SO-1", status: "confirmed", amount_total: 128000, price: { amount: 128000, currency: "CNY" } },
      { order_id: "SO-2", status: "delivered", amount_total: 45600, price: { amount: 45600, currency: "CNY" } },
    ])
  );
  ctrl.applyToolResult(
    makeTableCard("tbl_2", "华润", [
      { order_id: "SO-1", status: "confirmed", amount_total: 128000, price: { amount: 128000, currency: "CNY" } },
    ])
  );
  assert.equal(ctrl.state.history.length, 1, "Table search/filter/sort must update in-place without inflating history");

  // Money alias `price` deduplicated against `amount_total`; `confirmed` uses info (blue), `delivered` uses ok (green)
  const headers = root.querySelectorAll("th").map((th) => th.textContent);
  assert.ok(headers.some((h) => h.includes("订单总额") && h.includes("⇅")));
  assert.ok(!headers.some((h) => h.startsWith("金额")), "Duplicate price column must be hidden");
  assert.ok(root.querySelector(".oo-pill-info"), "confirmed status must render as blue info pill");

  // 2. Switching to another session or returning to Role/Mailbox home MUST clear history/breadcrumbs
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "entity",
        card_id: "ent_other_sess",
        ontology: "facility_repair",
        session_id: "m0_fac",
        mode: "live",
        clock_now: "2026-12-21T08:00:00Z",
        actor: { actor_id: "human:liuyifei", display_name: "刘亦菲", role: "DispatcherRole", rls_tags: {} },
        title: "报修工单 · T-101",
        payload: { view: "detail", entity_type: "RepairTicket", primary_key_field: "ticket_id", primary_key: "T-101", fields: [] },
        interactions: [],
      },
    })
  );
  assert.equal(ctrl.state.history.length, 0, "Cross-session switch must reset navigation history");

  // 3. Long-text description/technician_note renders as full-width <textarea>
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "service",
        card_id: "svc_ta_form",
        ontology: "facility_repair",
        session_id: "m0_fac",
        mode: "live",
        clock_now: "2026-12-21T08:00:00Z",
        actor: { actor_id: "human:liuyifei", display_name: "刘亦菲", role: "DispatcherRole", rls_tags: {} },
        title: "填写表单 · 受理新报修",
        payload: {
          phase: "form",
          target: { name: "create_repair_ticket", readonly: false, description: "受理新报修" },
          input_schema: {
            type: "object",
            properties: {
              description: { type: "string", description: "故障描述" },
              work_item_id: { type: "string", description: "关联协作待办编号（可选，留空自动生成）" },
            },
            required: ["description"],
          },
          params: {},
        },
        interactions: [],
      },
    })
  );
  const descCtrl = root.querySelector('[data-oo-field="description"]');
  assert.equal(descCtrl.tagName, "TEXTAREA", "description field must render as multi-line textarea");
  assert.doesNotMatch(root.querySelector(".oo-body").textContent, /关联协作待办编号（可选$/);
});

test("Round 1 M2 UI hardening: confirm-first Outbox preview, optional list[Value] 0 rows, Decimal/year formatting, Mailbox boolean toggle", async () => {
  const { doc, root } = createFakeDoc();
  const calls = [];
  const bridge = {
    canSendMessage: () => false,
    callServerTool: async (req) => {
      calls.push(req);
      return wrapToolResult({ ok: true });
    },
  };
  const ctrl = createM0CardController({ root, doc, bridge });

  // 1. High-risk form forces ⚠ 预演并确认 (no direct commit button), optional list[Value] starts with 0 rows, Decimal string preserved
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "service",
        card_id: "svc_r1_form",
        ontology: "generic_demo",
        session_id: "m0_r1",
        mode: "live",
        clock_now: "2026-12-21T08:00:00Z",
        actor: { actor_id: "human:op1", role: "Operator", rls_tags: {} },
        title: "填写表单 · 发起放款",
        payload: {
          phase: "form",
          requires_confirm: true,
          target: { name: "execute_transfer", readonly: false, description: "发起对外付款", requires_confirm: true },
          input_schema: {
            type: "object",
            $defs: {
              ItemLine: {
                type: "object",
                properties: {
                  memo: { type: "string", description: "摘要" },
                  net_amount: { anyOf: [{ type: "number" }, { type: "string", pattern: "^\\d+" }], description: "净额" },
                  tax_rate: { anyOf: [{ type: "number" }, { type: "string", pattern: "^\\d+" }], description: "税率" },
                },
                required: ["memo", "net_amount"],
              },
            },
            properties: {
              amount: { anyOf: [{ type: "number" }, { type: "string", pattern: "^\\d+" }], description: "总金额" },
              category: {
                type: "string",
                description: "类别",
                enum: ["A", "B"],
                "x-oo-choice-labels": { A: "差旅类", B: "办公类" },
              },
              extra_lines: { type: "array", description: "附加明细", default: [], items: { $ref: "#/$defs/ItemLine" } },
            },
            required: ["amount"],
          },
          params: {},
        },
        interactions: [],
      },
    })
  );

  const submitBtns = root.querySelectorAll("button").filter((b) => b.type === "submit");
  assert.equal(submitBtns.length, 1);
  assert.match(submitBtns[0].textContent, /预演并确认/);
  assert.ok(!root.querySelector('[data-oo-preview-btn="true"]'), "confirm-first form must not duplicate preview button");
  assert.equal(root.querySelectorAll('[data-oo-sub-field="memo"]').length, 0, "optional list[Value] must start with 0 rows");
  const catSel = root.querySelector('[data-oo-field="category"]');
  assert.match(catSel.textContent, /差旅类/);
  const amtInp = root.querySelector('[data-oo-field="amount"]');
  assert.equal(amtInp.type, "text");
  amtInp.value = "9999999999999999.05";
  await root.querySelector("form").dispatch("submit");
  assert.equal(calls.length, 1);
  assert.equal(calls[0].name, "dry_run_action");
  assert.equal(calls[0].arguments.params.amount, "9999999999999999.05");
  assert.deepEqual(calls[0].arguments.params.extra_lines, []);

  // 2. Dry-run preview renders ServiceOutbox section & Decimal/Year formatting
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "service",
        card_id: "svc_r1_dry",
        ontology: "generic_demo",
        session_id: "m0_r1",
        mode: "live",
        clock_now: "2026-12-21T08:00:00Z",
        actor: { actor_id: "human:op1", role: "Operator", rls_tags: {} },
        title: "变更预演 · 发起放款",
        payload: {
          phase: "dry_run_preview",
          target: { name: "execute_transfer", readonly: false, description: "发起对外付款" },
          staged_outbox: [
            {
              service_name: "ExternalGateway",
              service_label: "外部网关",
              operation: "push_cmd",
              operation_label: "推送指令",
              idempotency_key: "IDEM-1",
              params: { amount: "200.1", fiscal_year: 2026, secret_token: "***" },
            },
          ],
          diffs: [],
        },
        interactions: [],
      },
    })
  );
  assert.match(root.textContent, /即将外发的外部系统指令/);
  assert.match(root.textContent, /外部网关/);
  assert.match(root.textContent, /200\.10/);
  assert.match(root.textContent, /2026/);
  assert.doesNotMatch(root.textContent, /2,026/);

  // 3. Mailbox boolean receipt field renders explicit segmented toggle (not floating checkbox)
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "mailbox",
        card_id: "mb_r1_bool",
        ontology: "generic_demo",
        session_id: "m0_mb_r1",
        mode: "live",
        clock_now: "2026-12-21T08:00:00Z",
        actor: { actor_id: "ext:u1", role: "PartnerOrg", rls_tags: {} },
        title: "协作方 · 任务收件箱",
        payload: {
          target: { name: "PartnerOrg", display_name: "协作方", trust: "organ" },
          inbox: {
            open_count: 0,
            in_progress_count: 1,
            items: [
              {
                item_id: "WI-BOOL-1",
                status: "IN_PROGRESS",
                claimed_by: "ext:u1",
                summary: "核验审批",
                result_schema: {
                  type: "object",
                  properties: {
                    approved: { type: "boolean", description: "是否同意" },
                  },
                  required: ["approved"],
                },
                actions: [
                  {
                    id: "mb_complete_WI-BOOL-1",
                    label: "提交处理回执",
                    style: "primary",
                    execution: { tool: "work_items", params: { session_id: "m0_mb_r1", op: "complete", item_id: "WI-BOOL-1" } },
                  },
                ],
              },
            ],
          },
          history: { count: 0, items: [] },
        },
        interactions: [],
      },
    })
  );
  const submitBtnMb = root.querySelectorAll("button").find((b) => b.textContent.includes("提交处理回执"));
  await submitBtnMb.dispatch("click");
  const boolGrp = root.querySelector('[data-oo-result-field="approved"]');
  assert.ok(boolGrp, "expected segmented boolean toggle group");
  // Submitting without selecting required boolean must block with clear error
  await root.querySelector(".oo-inline-confirm").dispatch("submit");
  assert.equal(calls.length, 1);
  assert.match(root.querySelector(".oo-inline-confirm").textContent, /请选择必填项/);
  // Click Yes button and submit
  const yesBtn = boolGrp.querySelector('[data-oo-bool-choice="true"]');
  await yesBtn.dispatch("click");
  await root.querySelector(".oo-inline-confirm").dispatch("submit");
  assert.equal(calls.length, 2);
  assert.deepEqual(calls[1].arguments.result_payload, { approved: true });
});

test("Round 3 M2 UI ratchets: amount_excl_tax+tax_rate live sum, masked retry clears '***', child table choices & per-entity Diff states", async () => {
  const { doc, root } = createFakeDoc();
  const ctrl = createM0CardController({ root, doc, bridge: { canSendMessage: () => false, callServerTool: async () => wrapToolResult({ ok: true }) } });

  // 1. Multiline editor with amount_excl_tax + tax_rate computes exact tax-inclusive live total
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "service",
        card_id: "svc_r3_tax",
        ontology: "generic_demo",
        session_id: "m0_r3",
        mode: "live",
        clock_now: "2026-12-21T08:00:00Z",
        actor: { actor_id: "u:1", role: "Requester", rls_tags: {} },
        title: "填写表单 · 创建多行单据",
        payload: {
          phase: "form",
          target: { name: "create_doc", readonly: false, description: "创建多行单据" },
          input_schema: {
            type: "object",
            $defs: {
              RowIn: {
                type: "object",
                properties: {
                  amount_excl_tax: { anyOf: [{ type: "number" }, { type: "string", pattern: "^\\d+" }], description: "不含税金额" },
                  tax_rate: { anyOf: [{ type: "number" }, { type: "string", pattern: "^\\d+" }], description: "税率" },
                },
                required: ["amount_excl_tax", "tax_rate"],
              },
            },
            properties: {
              lines: { type: "array", description: "明细行", items: { $ref: "#/$defs/RowIn" } },
            },
            required: ["lines"],
          },
          params: {},
        },
        interactions: [],
      },
    })
  );
  const amt0 = root.querySelector('[data-oo-sub-field="amount_excl_tax"]');
  const rate0 = root.querySelector('[data-oo-sub-field="tax_rate"]');
  amt0.value = "200.00";
  rate0.value = "0.00";
  await amt0.dispatch("input");
  await root.querySelector('[data-oo-add-line="lines"]').dispatch("click");
  const amts = root.querySelectorAll('[data-oo-sub-field="amount_excl_tax"]');
  const rates = root.querySelectorAll('[data-oo-sub-field="tax_rate"]');
  amts[1].value = "500.00";
  rates[1].value = "0.06";
  await rates[1].dispatch("input");
  const sumTxt = root.querySelector(".oo-line-summary").textContent;
  assert.match(sumTxt, /不含税合计：¥700\.00/);
  assert.match(sumTxt, /预估税额：¥30\.00/);
  assert.match(sumTxt, /价税合计：¥730\.00/);

  // 2. Rejected card with masked field MUST NOT prefill input with literal '***'
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "service",
        card_id: "svc_r3_rej",
        ontology: "generic_demo",
        session_id: "m0_r3",
        mode: "live",
        clock_now: "2026-12-21T08:00:00Z",
        actor: { actor_id: "u:1", role: "Operator", rls_tags: {} },
        title: "校验未通过 · 更新保密信息",
        payload: {
          phase: "rejected",
          target: { name: "Profile.update_secret", readonly: false, description: "更新保密信息" },
          error: { code: "STATE_DRIFT_SINCE_DRY_RUN", message: "单据数据在您预演后已被他人更新" },
          input_schema: {
            type: "object",
            properties: {
              secret_val: { type: "string", description: "保密账号", "x-oo-masked": true },
            },
            required: ["secret_val"],
          },
          params: { secret_val: "***" },
        },
        interactions: [],
      },
    })
  );
  const secInp = root.querySelector('[data-oo-field="secret_val"]');
  assert.equal(secInp.value, "", "masked input must be cleared instead of prefilling '***'");
  assert.match(secInp.placeholder, /请重新输入/);

  // 3. Entity detail related_tables uses per-column choice_labels & table state_labels, and Service Diff isolates per-entity state_labels
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "entity",
        card_id: "ent_r3_child",
        ontology: "generic_demo",
        session_id: "m0_r3",
        mode: "live",
        clock_now: "2026-12-21T08:00:00Z",
        actor: { actor_id: "u:1", role: "Operator", rls_tags: {} },
        title: "主单 · M-1",
        payload: {
          view: "detail",
          entity_type: "MainDoc",
          primary_key_field: "doc_id",
          primary_key: "M-1",
          fields: [{ name: "doc_id", label: "单号", value: "M-1" }],
          related_tables: [
            {
              entity_type: "SubLine",
              label: "子明细",
              primary_key_field: "line_id",
              state_labels: { active: "生效", deducted: "已核减" },
              columns: [
                { name: "line_id", label: "行号" },
                { name: "kind", label: "类别", choice_labels: { cat_a: "甲类费用" } },
                { name: "status", label: "状态" },
              ],
              rows: [{ line_id: "L-1", kind: "cat_a", status: "deducted" }],
              count: 1,
            },
          ],
        },
        interactions: [],
      },
    })
  );
  assert.match(root.querySelector(".oo-tab-panel").textContent, /甲类费用/);
  assert.match(root.querySelector(".oo-tab-panel").textContent, /已核减/);

  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "service",
        card_id: "svc_r3_diff",
        ontology: "generic_demo",
        session_id: "m0_r3",
        mode: "live",
        clock_now: "2026-12-21T08:00:00Z",
        actor: { actor_id: "u:1", role: "Operator", rls_tags: {} },
        title: "变更预演 · 停用伙伴",
        payload: {
          phase: "dry_run_preview",
          state_labels: { active: "全局生效态" },
          target: { name: "Partner.ban", readonly: false, description: "停用伙伴" },
          staged_outbox: [
            {
              target: "ExtApi",
              service_label: "外部通道",
              operation: "push_ban",
              operation_label: "同步停用",
              param_labels: { partner_code: "伙伴编码" },
              params: { partner_code: "P-9" },
            },
          ],
          diffs: [
            {
              op: "UPDATE",
              entity_type: "Partner",
              entity_label: "合作伙伴",
              entity_id: "P-9",
              state_labels: { active: "合作中", banned: "已禁入" },
              changes: [{ field: "status", label: "合作状态", before: "active", after: "banned", masked: false }],
            },
          ],
        },
        interactions: [],
      },
    })
  );
  assert.match(root.textContent, /合作中/);
  assert.match(root.textContent, /已禁入/);
  assert.doesNotMatch(root.querySelector(".oo-table").textContent, /全局生效态/);
  assert.match(root.textContent, /伙伴编码：P-9/);
});

test("Bidirectional focus sync: Right->Left updateModelContext, Left->Right pollFocus, and Dirty-Form Guard", async () => {
  const { doc, root } = createFakeDoc();
  const contextUpdates = [];
  const remoteCard = {
    schema: "oo.card/v1",
    card_type: "entity",
    card_id: "card_remote_agent_2",
    ontology: "erp_procurement",
    session_id: "m0_sync_1",
    mode: "sandbox",
    clock_now: "2026-12-22T06:00:00Z",
    actor: { actor_id: "human:lin", display_name: "林采购", role: "BuyerRole", rls_tags: {} },
    title: "采购订单 · PO-999",
    payload: {
      view: "detail",
      entity_type: "PurchaseOrder",
      primary_key_field: "po_id",
      primary_key: "PO-999",
      fsm: { current: "rejected", legal_next: ["draft"] },
      fields: [{ name: "po_id", label: "采购单号", value: "PO-999", masked: false }],
      available_actions: [{ action: "ProcurementService.revise_purchase_order", description: "修改采购单" }],
    },
    interactions: [],
  };
  let pollCount = 0;
  const bridge = {
    canSendMessage: () => true,
    updateModelContext: async (text) => {
      contextUpdates.push(text);
    },
    callServerTool: async (req) => {
      if (req.name === "get_workbench_focus") {
        pollCount += 1;
        return wrapToolResult({ unchanged: false, focus_seq: 5, active_session_id: "m0_sync_1", card: remoteCard });
      }
      return wrapToolResult({ ok: true });
    },
  };
  const ctrl = createM0CardController({ root, doc, bridge });
  // 1. User opens a form card on right -> Right->Left silent context fires with session_id + sandbox mode
  ctrl.applyToolResult(
    wrapToolResult({
      focus_seq: 2,
      card: {
        schema: "oo.card/v1",
        card_type: "service",
        card_id: "card_form_1",
        ontology: "erp_procurement",
        session_id: "m0_sync_1",
        mode: "sandbox",
        clock_now: "2026-12-22T06:00:00Z",
        actor: { actor_id: "human:lin", display_name: "林采购", role: "BuyerRole", rls_tags: {} },
        title: "填写表单 · 创建采购单",
        payload: {
          phase: "form",
          target: { name: "ProcurementService.create_purchase_order", readonly: false },
          input_schema: { type: "object", properties: { remark: { type: "string", description: "备注" } } },
          params: {},
        },
        interactions: [],
      },
    })
  );
  assert.equal(contextUpdates.length, 1);
  assert.match(contextUpdates[0], /session_id: m0_sync_1/);
  assert.match(contextUpdates[0], /沙盘模式 \(sandbox\)/);

  // 2. User starts typing in form (dirty!) -> Left->Right pollFocus MUST NOT clobber the live form input DOM!
  const remarkInput = root.querySelector('[data-oo-field="remark"]');
  assert.ok(remarkInput);
  remarkInput.value = "实测防覆盖-键盘输入999";
  await root.querySelector("form").dispatch("input");
  assert.equal(ctrl.state.isFormDirty, true);
  await ctrl.pollFocus();
  assert.equal(pollCount, 1);
  assert.equal(ctrl.state.currentCard.card_id, "card_form_1");
  assert.ok(root.querySelector('[data-oo-dirty-guard="1"]'), "expected Dirty-Form Guard banner");
  assert.match(root.textContent, /左侧助手更新了「采购订单 · PO-999」/);
  // CRITICAL: live DOM input value MUST still be intact (not wiped by re-render!)
  assert.equal(root.querySelector('[data-oo-field="remark"]').value, "实测防覆盖-键盘输入999");

  // 2b. Clicking 「继续编辑」 dismisses banner while STILL preserving typed input value!
  const keepBtn = Array.from(root.querySelectorAll("button")).find((b) => b.textContent === "继续编辑");
  assert.ok(keepBtn);
  await keepBtn.dispatch("click");
  assert.equal(root.querySelector('[data-oo-dirty-guard="1"]'), null);
  assert.equal(root.querySelector('[data-oo-field="remark"]').value, "实测防覆盖-键盘输入999");

  // Trigger poll again & click 「切换查看」 -> switches to remoteCard & syncs Right->Left focus to PO-999!
  await ctrl.pollFocus();
  const swBtn = Array.from(root.querySelectorAll("button")).find((b) => b.textContent === "切换查看");
  assert.ok(swBtn);
  await swBtn.dispatch("click");
  assert.equal(ctrl.state.currentCard.card_id, "card_remote_agent_2");
  assert.equal(ctrl.state.isFormDirty, false);
  assert.equal(contextUpdates.length, 2);
  assert.match(contextUpdates[1], /PurchaseOrder \(po_id=PO-999\)/);
  assert.match(contextUpdates[1], /当前状态: rejected/);
});

test("Dirty form preserves typed inputs on server validation error & session pills disambiguate duplicates with #last4", async () => {
  const { doc, root } = createFakeDoc();
  const bridge = {
    canSendMessage: () => true,
    callServerTool: async (req) => {
      if (req.name === "dry_run_action") {
        return {
          structuredContent: {
            ok: false,
            error: "INVALID_PARAMS",
            message: "参数校验未通过：第 1 行「含税单价（元）」必须大于 0。",
          },
          isError: true,
        };
      }
      return wrapToolResult({ ok: true });
    },
  };
  const ctrl = createM0CardController({ root, doc, bridge });
  ctrl.applyToolResult(
    wrapToolResult({
      sessions: [
        { session_id: "m0_aaaa1111", ontology: "erp_procurement", ontology_label: "采购", role: "BuyerRole", role_label: "采购专员", mode: "sandbox" },
        { session_id: "m0_bbbb2222", ontology: "erp_procurement", ontology_label: "采购", role: "BuyerRole", role_label: "采购专员", mode: "sandbox" },
        { session_id: "m0_cccc3333", ontology: "facility_repair", ontology_label: "园区报修", role: "DispatcherRole", role_label: "调度员", mode: "sandbox" },
      ],
      card: {
        schema: "oo.card/v1",
        card_type: "service",
        card_id: "card_form_val_1",
        ontology: "erp_procurement",
        session_id: "m0_aaaa1111",
        mode: "sandbox",
        clock_now: "2026-12-22T06:00:00Z",
        actor: { actor_id: "human:lin", display_name: "林采购", role: "BuyerRole", rls_tags: {} },
        title: "填写表单 · 创建采购单",
        payload: {
          phase: "form",
          target: { name: "ProcurementService.create_purchase_order", readonly: false },
          input_schema: {
            type: "object",
            properties: {
              remark: { type: "string", description: "备注" },
              unit_price: { type: "number", description: "含税单价（元）" },
            },
            required: ["unit_price"],
          },
          params: {},
        },
        interactions: [],
      },
    })
  );

  // 1-line compact identity switcher keeps top bar clean & isolates other ontologies into selector
  const swBar = root.querySelector(".oo-switcher-bar");
  assert.ok(swBar, "expected 1-line compact identity switcher bar");
  assert.match(swBar.textContent, /采购专员/);
  const swToggle = root.querySelector('[data-oo-switcher-toggle="1"]');
  assert.ok(swToggle);
  await swToggle.dispatch("click");
  const ontoSel = root.querySelector('[data-oo-switcher-ontology="1"]');
  assert.ok(ontoSel, "expected ontology selector when multiple ontologies exist");
  assert.match(ontoSel.textContent, /园区报修/);
  await swToggle.dispatch("click"); // close popover before testing dirty form

  // User types values and triggers server-side validation error -> form MUST NOT be wiped!
  const remarkInp = root.querySelector('[data-oo-field="remark"]');
  const priceInp = root.querySelector('[data-oo-field="unit_price"]');
  remarkInp.value = "急单勿丢";
  priceInp.value = "-5";
  await root.querySelector("form").dispatch("input");
  await root.querySelector("form").dispatch("submit");

  assert.equal(root.querySelector('[data-oo-field="remark"]').value, "急单勿丢");
  assert.equal(root.querySelector('[data-oo-field="unit_price"]').value, "-5");
  const bannerHost = root.querySelector(".oo-banner-host");
  assert.ok(bannerHost, "expected dedicated in-place banner host");
  assert.match(bannerHost.textContent, /参数校验未通过：第 1 行「含税单价（元）」必须大于 0。/);
});

test("Facility 7-point M2 UI upgrades: positive close style, reassign placeholder, hideSessionBar, Chinese sync msg & mailbox assignee filter", async () => {
  const { doc, root } = createFakeDoc();
  const calls = [];
  const bridge = {
    canSendMessage: () => true,
    callServerTool: async (req) => {
      calls.push(req);
      return wrapToolResult({ ok: true });
    },
  };
  const ctrl = createM0CardController({ root, doc, bridge });

  // 1. Positive terminal action (close: style=primary, requires_confirm=true) is NOT red danger, yet still routes through dry_run_action;
  //    reassign form uses x-oo-current-value placeholder instead of prefilling old technician; hideSessionBar hides duplicate bar.
  ctrl.setHostOptions({ hideSessionBar: true });
  ctrl.applyToolResult(
    wrapToolResult({
      sessions: [{ session_id: "s_fac", ontology: "facility_repair", role: "DispatcherRole", mode: "live" }],
      card: {
        schema: "oo.card/v1",
        card_type: "entity",
        card_id: "card_fac_1",
        ontology: "facility_repair",
        ontology_label: "园区设施报修",
        session_id: "s_fac",
        mode: "live",
        clock_now: "2026-12-22T06:00:00Z",
        actor: { actor_id: "human:dispatcherrole_01", display_name: "物业调度员", role: "DispatcherRole", rls_tags: {} },
        title: "报修工单 · T-001",
        payload: {
          view: "detail",
          entity_type: "RepairTicket",
          primary_key_field: "ticket_id",
          primary_key: "T-001",
          role_labels: { DispatcherRole: "物业调度员" },
          fields: [{ name: "ticket_id", label: "工单编号", value: "T-001" }],
          available_actions: [
            {
              action: "RepairTicket.close",
              description: "验收关单",
              style: "primary",
              requires_confirm: true,
              prefill: { ticket_id: "T-001" },
              input_schema: { type: "object", properties: { ticket_id: { type: "string" } }, required: ["ticket_id"] },
            },
            {
              action: "RepairTicket.cancel",
              description: "取消报修",
              style: "danger",
              requires_confirm: true,
              prefill: { ticket_id: "T-001" },
              input_schema: { type: "object", properties: { ticket_id: { type: "string" } }, required: ["ticket_id"] },
            },
            {
              action: "RepairTicket.reassign",
              description: "改派外勤维修工",
              style: "primary",
              requires_confirm: false,
              prefill: { ticket_id: "T-001" },
              input_schema: {
                type: "object",
                properties: {
                  ticket_id: { type: "string" },
                  technician_name: { type: "string", description: "指派维修工", "x-oo-current-value": "刘师傅" },
                },
                required: ["ticket_id", "technician_name"],
              },
            },
          ],
        },
        interactions: [],
      },
    })
  );

  // hideSessionBar suppressed duplicate session switcher
  assert.equal(root.querySelector(".oo-session-bar"), null);
  const allBtns = root.querySelectorAll("button");
  const closeBtn = allBtns.find((b) => b.textContent.includes("验收关单"));
  const cancelBtn = allBtns.find((b) => b.textContent.includes("取消报修"));
  assert.ok(closeBtn && !closeBtn.className.includes("oo-btn-danger"), "positive close must NOT use danger class");
  assert.doesNotMatch(closeBtn.textContent, /⚠/);
  assert.ok(cancelBtn && cancelBtn.className.includes("oo-btn-danger") && cancelBtn.textContent.includes("⚠"));

  // Clicking close still routes to dry_run_action (requires_confirm=true preserved)
  await closeBtn.dispatch("click");
  assert.equal(calls.length, 1);
  assert.equal(calls[0].name, "dry_run_action");

  // Reassign form shows current value as placeholder instead of prefilling old technician
  const reassignBtn = root.querySelectorAll("button").find((b) => b.textContent.includes("改派"));
  await reassignBtn.dispatch("click");
  const techInp = root.querySelector('[data-oo-field="technician_name"]');
  assert.equal(techInp.value || "", "");
  assert.match(techInp.placeholder, /当前值：刘师傅/);

  // buildSyncMessage uses Chinese ontology_label & Chinese role label
  const syncMsg = buildSyncMessage(ctrl.state.currentCard);
  assert.match(syncMsg, /园区设施报修 · 物业调度员/);
  assert.doesNotMatch(syncMsg, /facility_repair|DispatcherRole/);

  // 2. Mailbox per-person assignee filter pills when >= 2 assignees exist
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "mailbox",
        card_id: "card_mb_flt",
        ontology: "facility_repair",
        session_id: "s_mb",
        mode: "live",
        clock_now: "2026-12-22T06:00:00Z",
        actor: { actor_id: "organ:fieldtechnicianorgan_01", display_name: "外勤维修工终端", role: "FieldTechnicianOrgan", rls_tags: {} },
        title: "外勤维修工终端 · 任务收件箱",
        payload: {
          inbox: {
            open_count: 2,
            in_progress_count: 0,
            items: [
              { item_id: "WI-1", status: "OPEN", summary: "修空调", payload: { technician_name: "王师傅" }, actions: [] },
              { item_id: "WI-2", status: "OPEN", summary: "换灯泡", payload: { technician_name: "李师傅" }, actions: [] },
            ],
          },
          history: [],
        },
        interactions: [],
      },
    })
  );
  const fltBar = root.querySelector('[data-oo-mailbox-filter="1"]');
  assert.ok(fltBar, "expected mailbox per-person filter bar");
  assert.match(fltBar.textContent, /全部（2）/);
  assert.match(fltBar.textContent, /王师傅（1）/);
  assert.match(fltBar.textContent, /李师傅（1）/);
  const wangBtn = fltBar.querySelectorAll("button").find((b) => b.textContent.includes("王师傅"));
  await wangBtn.dispatch("click");
  const visibleText = root.querySelector(".oo-mailbox-filtered-list").textContent;
  assert.match(visibleText, /修空调/);
  assert.doesNotMatch(visibleText, /换灯泡/);
});

test("Identity Switcher dual mode: Production view vs Directory popover (>5 auto-collapse, search, pool/personal badges, lazy activation)", async () => {
  const { doc, root } = createFakeDoc();
  const calls = [];
  const fakeRoster = {
    ontology: "facility_repair",
    ontology_label: "园区设施报修",
    mode: "live",
    runtime_module: "examples.facility.runtime.facility_runtime",
    db_path: "/tmp/fac.sqlite3",
    internal_roles: [
      {
        role: "DispatcherRole",
        role_label: "物业调度员",
        surface: "role",
        pool_pending: 2,
        total_pending: 4,
        actors: [
          { actor_id: "human:ldh", display_name: "刘德华", role: "DispatcherRole", role_label: "物业调度员", surface: "role", rls_tags: {}, personal_pending: 2, is_default: false },
          { actor_id: "human:lyf", display_name: "刘亦菲", role: "DispatcherRole", role_label: "物业调度员", surface: "role", rls_tags: {}, personal_pending: 0, is_default: false },
        ],
        default_actor: { actor_id: "m0:DispatcherRole", display_name: "物业调度员（通用视角）", role: "DispatcherRole", role_label: "物业调度员", surface: "role", rls_tags: {}, personal_pending: 0, is_default: true },
      },
      {
        role: "FinanceReviewer",
        role_label: "财务复核员",
        surface: "role",
        pool_pending: 1,
        total_pending: 3,
        actors: [
          { actor_id: "human:f1", display_name: "财一", role: "FinanceReviewer", role_label: "财务复核员", surface: "role", rls_tags: {}, personal_pending: 1, is_default: false },
          { actor_id: "human:f2", display_name: "财二", role: "FinanceReviewer", role_label: "财务复核员", surface: "role", rls_tags: {}, personal_pending: 0, is_default: false },
          { actor_id: "human:f3", display_name: "财三", role: "FinanceReviewer", role_label: "财务复核员", surface: "role", rls_tags: {}, personal_pending: 0, is_default: false },
          { actor_id: "human:f4", display_name: "财四", role: "FinanceReviewer", role_label: "财务复核员", surface: "role", rls_tags: {}, personal_pending: 0, is_default: false },
          { actor_id: "human:f5", display_name: "财五", role: "FinanceReviewer", role_label: "财务复核员", surface: "role", rls_tags: {}, personal_pending: 0, is_default: false },
          { actor_id: "human:f6", display_name: "王五复核", role: "FinanceReviewer", role_label: "财务复核员", surface: "role", rls_tags: {}, personal_pending: 0, is_default: false },
        ],
        default_actor: null,
      },
    ],
    external_organs: [
      {
        role: "FieldTechnicianOrgan",
        role_label: "外勤维修工终端",
        surface: "mailbox",
        pool_pending: 3,
        total_pending: 4,
        actors: [
          { actor_id: "organ:zs", display_name: "张三", role: "FieldTechnicianOrgan", role_label: "外勤维修工终端", surface: "mailbox", rls_tags: {}, personal_pending: 1, is_default: false },
        ],
        default_actor: null,
      },
    ],
  };

  const bridge = {
    canSendMessage: () => true,
    callServerTool: async (req) => {
      calls.push(req);
      if (req.name === "world_ops" && req.arguments.op === "identity_directory") {
        return wrapToolResult({
          switcher_mode: "directory",
          sessions: [
            { session_id: "s_ldh", ontology: "facility_repair", ontology_label: "园区设施报修", role: "DispatcherRole", role_label: "物业调度员", surface: "role", actor_id: "human:ldh", display_name: "刘德华", mode: "live", world_id: "live", runtime_module: fakeRoster.runtime_module, db_path: fakeRoster.db_path },
          ],
          roster: fakeRoster,
        });
      }
      return wrapToolResult({ ok: true, sessions: [] });
    },
  };
  const ctrl = createM0CardController({ root, doc, bridge });

  // A. Strict Production mode with 1 identity -> read-only 1-line badge, NO switch button!
  ctrl.applyToolResult(
    wrapToolResult({
      switcher_mode: "production",
      sessions: [
        { session_id: "s_ldh", ontology: "facility_repair", ontology_label: "园区设施报修", role: "DispatcherRole", role_label: "物业调度员", surface: "role", actor_id: "human:ldh", display_name: "刘德华", mode: "live", world_id: "live" },
      ],
      card: {
        schema: "oo.card/v1", card_type: "role", card_id: "c_prod_1", ontology: "facility_repair", session_id: "s_ldh", mode: "live",
        clock_now: "2026-12-22T07:00:00Z", actor: { actor_id: "human:ldh", display_name: "刘德华", role: "DispatcherRole", rls_tags: {} },
        title: "物业调度员 · 上岗工作台", payload: { role: { name: "DispatcherRole", sops: [] }, inbox: { open_count: 0, items: [] }, shortcuts: { write_ops: [], readonly_ops: [], entities: [] } }, interactions: [],
      },
    })
  );
  assert.equal(root.querySelector('[data-oo-switcher-toggle="1"]'), null, "single-identity production mode must hide switch button");
  assert.match(root.querySelector(".oo-switcher-bar").textContent, /刘德华 · 物业调度员/);

  // B. Production mode with 2 own roles -> shows ONLY "我的可用岗位", never calls identity_directory!
  ctrl.applyToolResult(
    wrapToolResult({
      switcher_mode: "production",
      sessions: [
        { session_id: "s_ldh", ontology: "facility_repair", ontology_label: "园区设施报修", role: "DispatcherRole", role_label: "物业调度员", surface: "role", actor_id: "human:ldh", display_name: "刘德华", mode: "live", world_id: "live" },
        { session_id: "s_ldh_rev", ontology: "facility_repair", ontology_label: "园区设施报修", role: "AuditRole", role_label: "质量巡检", surface: "role", actor_id: "human:ldh", display_name: "刘德华", mode: "live", world_id: "live" },
      ],
      card: {
        schema: "oo.card/v1", card_type: "role", card_id: "c_prod_2", ontology: "facility_repair", session_id: "s_ldh", mode: "live",
        clock_now: "2026-12-22T07:00:00Z", actor: { actor_id: "human:ldh", display_name: "刘德华", role: "DispatcherRole", rls_tags: {} },
        title: "物业调度员 · 上岗工作台", payload: { role: { name: "DispatcherRole", sops: [] }, inbox: { open_count: 0, items: [] }, shortcuts: { write_ops: [], readonly_ops: [], entities: [] } }, interactions: [],
      },
    })
  );
  await root.querySelector('[data-oo-switcher-toggle="1"]').dispatch("click");
  assert.match(root.querySelector('[data-oo-switcher-popover="1"]').textContent, /我的可用岗位/);
  assert.equal(calls.length, 0, "production mode must never query company-wide identity_directory");

  // C. Directory mode (Demo / Admin): opens popover, loads roster, <=5 expanded, >5 auto-collapsed, default folded in 其它
  ctrl.state._switcherOpen = false;
  ctrl.applyToolResult(
    wrapToolResult({
      switcher_mode: "directory",
      roster: fakeRoster,
      sessions: [
        { session_id: "s_ldh", ontology: "facility_repair", ontology_label: "园区设施报修", role: "DispatcherRole", role_label: "物业调度员", surface: "role", actor_id: "human:ldh", display_name: "刘德华", mode: "live", world_id: "live", runtime_module: fakeRoster.runtime_module, db_path: fakeRoster.db_path },
      ],
      card: {
        schema: "oo.card/v1", card_type: "role", card_id: "c_dir_1", ontology: "facility_repair", session_id: "s_ldh", mode: "live",
        clock_now: "2026-12-22T07:00:00Z", actor: { actor_id: "human:ldh", display_name: "刘德华", role: "DispatcherRole", rls_tags: {} },
        title: "物业调度员 · 上岗工作台", payload: { role: { name: "DispatcherRole", sops: [] }, inbox: { open_count: 0, items: [] }, shortcuts: { write_ops: [], readonly_ops: [], entities: [] } }, interactions: [],
      },
    })
  );
  await root.querySelector('[data-oo-switcher-toggle="1"]').dispatch("click");
  const popText = root.querySelector('[data-oo-switcher-popover="1"]').textContent;
  assert.match(popText, /物业调度员（2 人 · 池内 2 待领）/);
  assert.match(popText, /刘德华/);
  assert.match(popText, /刘亦菲/);
  assert.match(popText, /财务复核员（6 人 · 池内 1 待领）/);
  // >5 actors group is collapsed by default -> "王五复核" is hidden until searched or expanded
  assert.doesNotMatch(popText, /王五复核/);
  // Default generic actor is folded inside 其它
  assert.match(popText, /其它（通用默认视角/);
  assert.doesNotMatch(popText, /物业调度员（通用视角）/);

  // Search immediately reveals actor inside collapsed >5 group & clicking lazily calls open_session!
  const searchInp = root.querySelector('[data-oo-switcher-search="1"]');
  searchInp.value = "王五复核";
  await searchInp.dispatch("input");
  const wfBtn = root.querySelector('[data-oo-switcher-item="human:f6"]');
  assert.ok(wfBtn, "expected search to reveal actor inside >5 collapsed group");
  await wfBtn.dispatch("click");
  const openCall = calls.find((c) => c.name === "open_session");
  assert.ok(openCall, "clicking unactivated actor must lazily call open_session");
  assert.equal(openCall.arguments.actor_id, "human:f6");
  assert.equal(openCall.arguments.role, "FinanceReviewer");
  assert.equal(openCall.arguments.mode, "live");
});

test("Track A UI fixes: sandbox sync_status clarity & Mailbox 1-click Quick Approve", async () => {
  const { doc, root } = createFakeDoc();
  const calls = [];
  const bridge = {
    canSendMessage: () => true,
    callServerTool: async (req) => {
      calls.push(req);
      return wrapToolResult({ ok: true });
    },
  };
  const ctrl = createM0CardController({ root, doc, bridge });

  // 1. In sandbox mode, sync_status='pending' renders '🧪 沙盘隔离（未外发）' instead of misleading '待同步'
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "entity",
        card_id: "card_sb_sync",
        ontology: "huaxia_erp",
        session_id: "s_sb",
        mode: "sandbox",
        clock_now: "2026-12-22T08:00:00Z",
        actor: { actor_id: "human:lin", display_name: "林采购", role: "BuyerRole", rls_tags: {} },
        title: "采购订单 · PO-SB-1",
        payload: {
          view: "detail",
          entity_type: "PurchaseOrder",
          primary_key_field: "po_id",
          primary_key: "PO-SB-1",
          fields: [
            { name: "po_id", label: "采购单号", value: "PO-SB-1" },
            { name: "erp_sync_status", label: "外部同步状态", value: "pending" },
          ],
          available_actions: [],
        },
        interactions: [],
      },
    })
  );
  assert.match(root.textContent, /🧪 沙盘隔离（未外发）/);

  // 2. OPEN approval Mailbox WorkItem with boolean `approved` schema exposes 1-click '⚡ 一键同意'
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "mailbox",
        card_id: "card_mb_quick",
        ontology: "huaxia_erp",
        session_id: "s_mb_wang",
        mode: "live",
        clock_now: "2026-12-22T08:00:00Z",
        actor: { actor_id: "organ:director_wang", display_name: "王总监", role: "ApprovalMailboxOrgan", rls_tags: {} },
        title: "王总监 · 审批收件箱",
        payload: {
          inbox: {
            open_count: 1,
            in_progress_count: 0,
            items: [
              {
                item_id: "WI-APR-1",
                status: "OPEN",
                summary: "审批大额采购单 PO-2026-009（¥12,000）",
                result_schema: {
                  type: "object",
                  properties: {
                    approved: { type: "boolean", description: "是否同意" },
                    comment: { type: "string", description: "审批意见" },
                  },
                  required: ["approved"],
                },
                actions: [
                  {
                    id: "start_WI-APR-1",
                    label: "接单开工",
                    style: "primary",
                    execution: { tool: "work_items", params: { session_id: "s_mb_wang", op: "start", item_id: "WI-APR-1" } },
                  },
                ],
              },
            ],
          },
          history: [],
        },
        interactions: [],
      },
    })
  );
  const quickBtn = root.querySelector('[data-oo-quick-approve="WI-APR-1"]');
  assert.ok(quickBtn, "expected 1-click Quick Approve button on boolean approval WorkItem");
  await quickBtn.dispatch("click");
  assert.equal(calls.length, 2);
  assert.equal(calls[0].name, "work_items");
  assert.equal(calls[0].arguments.op, "start");
  assert.equal(calls[1].name, "work_items");
  assert.equal(calls[1].arguments.op, "complete");
  assert.deepEqual(calls[1].arguments.result_payload, { approved: true });
});

test("Round v3 M2 UI ratchets: sandbox switcher world default, IME-safe search, setLoading dirty guard, qty*price+tax summary, quick-approve rollback, money limit commas & mailbox per-item labels", async () => {
  const { formatValue } = await import("../src/renderer.js");
  const { formatSandboxSyncDisplay } = await import("../src/focus_sync.js");

  // 1. Money limit with '年度' in Chinese label still gets thousand separators, while pure fiscal_year stays unformatted
  assert.equal(formatValue("5000000.00", "annual_credit_limit", "年度授信限额（元）"), "5,000,000.00");
  assert.equal(formatValue("50000.00", "annual_budget_limit", "年度预算限额（元）"), "50,000.00");
  assert.equal(formatValue(2026, "fiscal_year", "年度"), "2026");

  // 2. formatSandboxSyncDisplay must NOT falsely label unsubmitted draft docs as sandbox-isolated
  assert.equal(formatSandboxSyncDisplay("sandbox", "sync_status", "pending", "draft"), null);
  assert.equal(formatSandboxSyncDisplay("sandbox", "sync_status", "pending", "approved")?.text, "🧪 沙盘隔离（未外发）");

  // 3. Sandbox switcher defaults to current sandbox world (NOT live), keeps <input> intact during search (IME safe), resets search on select
  const { doc, root } = createFakeDoc();
  const swCalls = [];
  const ctrl = createM0CardController({
    root,
    doc,
    bridge: {
      canSendMessage: () => false,
      callServerTool: async (req) => {
        swCalls.push(req);
        if (req.name === "world_ops" && req.arguments.op === "identity_directory") {
          return wrapToolResult({
            switcher_mode: "directory",
            roster: {
              ontology: "lease_v3",
              mode: "sandbox",
              world_id: "sb_abc123",
              internal_roles: [
                {
                  role: "RiskRole",
                  role_label: "风控初审",
                  surface: "role",
                  pool_pending: 2,
                  total_pending: 2,
                  actors: [
                    { actor_id: "ru:1", display_name: "周风控", role: "RiskRole", role_label: "风控初审", surface: "role", rls_tags: { region: "CN-EAST" }, personal_pending: 1 },
                  ],
                },
              ],
              external_organs: [],
            },
          });
        }
        return wrapToolResult({ ok: true });
      },
    },
  });
  ctrl.applyToolResult(
    wrapToolResult({
      switcher_mode: "directory",
      sessions: [
        { session_id: "s_live_1", ontology: "lease_v3", ontology_label: "租赁业务", role: "MgrRole", role_label: "客户经理", surface: "role", actor_id: "lm:1", display_name: "林经理", mode: "live", world_id: "live", rls_tags: { region: "CN-EAST" } },
        { session_id: "s_sb_1", ontology: "lease_v3", ontology_label: "租赁业务", role: "MgrRole", role_label: "客户经理", surface: "role", actor_id: "lm:1", display_name: "林经理", mode: "sandbox", world_id: "sb_abc123", rls_tags: { region: "CN-EAST" } },
      ],
      card: {
        schema: "oo.card/v1",
        card_type: "role",
        card_id: "c_sb_role",
        ontology: "lease_v3",
        session_id: "s_sb_1",
        mode: "sandbox",
        clock_now: "2026-12-22T10:00:00Z",
        actor: { actor_id: "lm:1", display_name: "林经理", role: "MgrRole", rls_tags: { region: "CN-EAST" } },
        title: "客户经理 · 上岗工作台",
        payload: { role: { name: "MgrRole", display_name: "客户经理", sops: [] }, inbox: { open_count: 0, in_progress_count: 0, items: [] }, shortcuts: { write_ops: [], readonly_ops: [], entities: [] } },
        interactions: [],
      },
    })
  );
  const toggleBtn = root.querySelector('[data-oo-switcher-toggle="1"]');
  await toggleBtn.dispatch("click");
  // Selected world in sandbox session MUST default to sb_abc123 (NOT live!)
  const wSel = root.querySelector('[data-oo-switcher-world="1"]');
  assert.ok(wSel);
  const selOpt = Array.from(wSel.children).find((o) => o.selected);
  assert.equal(selOpt.value, "sb_abc123", "sandbox switcher must default to current sandbox world, never live");
  // Typing in search input MUST NOT destroy/recreate the <input> element (IME composition safe!)
  const searchInpBefore = root.querySelector('[data-oo-switcher-search="1"]');
  assert.ok(searchInpBefore);
  searchInpBefore.value = "周风控";
  await searchInpBefore.dispatch("input");
  const searchInpAfter = root.querySelector('[data-oo-switcher-search="1"]');
  assert.strictEqual(searchInpBefore, searchInpAfter, "search input must not be destroyed on input event");
  // Clicking lazy colleague inside sandbox passes sandbox_peer_session_id + mode='sandbox' + ui_initiated=true and clears search
  const ruBtn = root.querySelector('[data-oo-switcher-item="ru:1"]');
  assert.ok(ruBtn);
  await ruBtn.dispatch("click");
  // Let the async open_session mock finish settling before testing section 4
  await new Promise((r) => setTimeout(r, 0));
  const openAct = swCalls.find((c) => c.name === "open_session");
  assert.ok(openAct);
  assert.equal(openAct.arguments.mode, "sandbox");
  assert.equal(openAct.arguments.sandbox_peer_session_id, "s_sb_1");
  assert.equal(openAct.arguments.ui_initiated, true);
  assert.equal(ctrl.state._switcherUi.query, "");

  // 4. setLoading() preserves dirty form DOM, qty*unit_price+tax_rate computes tax-inclusive live total,
  //    and optional nullable list[Value] starts with 0 rows
  ctrl.applyToolResult(
    wrapToolResult({
      focus_seq: 10,
      card: {
        schema: "oo.card/v1",
        card_type: "service",
        card_id: "c_form_tax",
        ontology: "lease_v3",
        session_id: "s_sb_1",
        mode: "sandbox",
        clock_now: "2026-12-22T10:00:00Z",
        actor: { actor_id: "lm:1", role: "MgrRole", rls_tags: {} },
        title: "填写合同明细",
        payload: {
          phase: "form",
          target: { name: "LeaseService.create", readonly: false, description: "创建合同" },
          input_schema: {
            type: "object",
            properties: {
              lines: {
                type: "array",
                description: "装备明细",
                items: { $ref: "#/$defs/LineItem" },
              },
              deductions: {
                anyOf: [{ type: "array", items: { $ref: "#/$defs/DedItem" } }, { type: "null" }],
                default: null,
                description: "核减装备明细列表",
              },
              remark: { type: "string", description: "备注" },
            },
            required: ["lines"],
            $defs: {
              LineItem: {
                type: "object",
                properties: {
                  qty: { type: "integer", description: "数量" },
                  unit_price_excl_tax: { type: "string", format: "decimal", description: "不含税单价" },
                  tax_rate: { type: "string", format: "decimal", description: "税率" },
                },
                required: ["qty", "unit_price_excl_tax", "tax_rate"],
              },
              DedItem: {
                type: "object",
                properties: {
                  reason: { type: "string", description: "核减原因" },
                },
                required: ["reason"],
              },
            },
          },
          params: {
            lines: [
              { qty: 1, unit_price_excl_tax: "1000.00", tax_rate: "0.06" },
              { qty: 2, unit_price_excl_tax: "500.00", tax_rate: "0.13" },
            ],
          },
        },
        interactions: [],
      },
    })
  );
  // Optional nullable array starts with 0 rows!
  const dedEditor = root.querySelector('[data-oo-line-editor="deductions"]');
  assert.ok(dedEditor && dedEditor.textContent.includes("共 0 行明细"));
  // qty * unit_price_excl_tax + tax_rate live summary shows excl-tax, tax, and grand total!
  const linesEditor = root.querySelector('[data-oo-line-editor="lines"]');
  assert.ok(linesEditor.textContent.includes("不含税合计：¥2,000.00"), linesEditor.textContent);
  assert.ok(linesEditor.textContent.includes("预估税额：¥190.00"), linesEditor.textContent);
  assert.ok(linesEditor.textContent.includes("价税合计：¥2,190.00"), linesEditor.textContent);

  // Dirty form survives setLoading() intact (no DOM wipe!)
  const remInp = root.querySelector('[data-oo-field="remark"]');
  remInp.value = "用户未保存草稿";
  await root.querySelector("form").dispatch("input");
  ctrl.setLoading("后台正在同步...");
  assert.strictEqual(root.querySelector('[data-oo-field="remark"]'), remInp);
  assert.equal(root.querySelector('[data-oo-field="remark"]').value, "用户未保存草稿");

  // 5. Quick Approve auto-releases back to OPEN if complete fails
  const qaCalls = [];
  const { doc: qaDoc, root: qaRoot } = createFakeDoc();
  const qaCtrl = createM0CardController({
    root: qaRoot,
    doc: qaDoc,
    bridge: {
      canSendMessage: () => false,
      callServerTool: async (req) => {
        qaCalls.push(req);
        if (req.arguments.op === "complete") {
          return { isError: true, content: [{ type: "text", text: JSON.stringify({ ok: false, error: "SOD_VIOLATION", message: "利益冲突拦截" }) }] };
        }
        return wrapToolResult({ ok: true });
      },
    },
  });
  qaCtrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "mailbox",
        card_id: "c_mb_qa_rb",
        ontology: "lease_v3",
        session_id: "s_mb_1",
        mode: "live",
        clock_now: "2026-12-22T10:00:00Z",
        actor: { actor_id: "cc:1", role: "CreditCommittee", rls_tags: {} },
        title: "授信评审委员会 · 任务收件箱",
        payload: {
          field_labels: { title: "集采事由" },
          inbox: {
            open_count: 1,
            in_progress_count: 0,
            items: [
              {
                item_id: "WI-QA-RB",
                status: "OPEN",
                summary: "审批租赁合同",
                payload: { contract_id: "FLC-1", title: "跨海盾构项目" },
                payload_field_labels: { title: "租赁项目名称" },
                result_schema: { type: "object", properties: { approved: { type: "boolean" } }, required: ["approved"] },
                actions: [{ id: "st_1", label: "认领开始", style: "primary", execution: { tool: "work_items", params: { session_id: "s_mb_1", op: "start", item_id: "WI-QA-RB" } } }],
              },
            ],
          },
          history: { count: 0, items: [] },
        },
        interactions: [],
      },
    })
  );
  // Per-item payload_field_labels wins over global field_labels (租赁项目名称, NOT 集采事由)
  const kvNode = qaRoot.querySelector(".oo-kv");
  assert.ok(kvNode);
  assert.match(kvNode.textContent, /租赁项目名称：跨海盾构项目/);
  assert.doesNotMatch(kvNode.textContent, /集采事由/);
  const qaBtn = qaRoot.querySelector('[data-oo-quick-approve="WI-QA-RB"]');
  await qaBtn.dispatch("click");
  assert.deepEqual(qaCalls.map((c) => c.arguments.op), ["start", "complete", "release"]);
});

test("RFC-0004 Role card collapsible module & kind entity grouping for large ontologies", async () => {
  const { doc, root } = createFakeDoc();
  const calls = [];
  const bridge = {
    canSendMessage: () => false,
    callServerTool: async (req) => {
      calls.push(req);
      return wrapToolResult({ ok: true });
    },
  };
  const ctrl = createM0CardController({ root, doc, bridge });

  // Case 1: Large ontology (>6 entities across >=2 modules) groups by module, with master-only module collapsed by default
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "role",
        card_id: "card_role_mod",
        ontology: "erp_multi_mod",
        session_id: "s_mod_1",
        mode: "live",
        clock_now: "2026-12-23T10:00:00Z",
        actor: { actor_id: "human:mgr", role: "OpsMgr", rls_tags: {} },
        title: "运营总监工作台",
        payload: {
          role: "OpsMgr",
          sop_handbook: [],
          shortcuts: {
            entities: ["OrderDoc", "ShipDoc", "InvoiceDoc", "StockLedger", "Supplier", "Warehouse", "SkuMaster"],
            entity_labels: {
              OrderDoc: "订单",
              ShipDoc: "发货单",
              InvoiceDoc: "发票",
              StockLedger: "库存台账",
              Supplier: "供应商",
              Warehouse: "仓库",
              SkuMaster: "商品档案",
            },
            entity_kinds: {
              OrderDoc: "document",
              ShipDoc: "document",
              InvoiceDoc: "document",
              StockLedger: "ledger",
              Supplier: "master",
              Warehouse: "master",
              SkuMaster: "master",
            },
            entity_modules: {
              OrderDoc: "trade",
              ShipDoc: "trade",
              InvoiceDoc: "trade",
              StockLedger: "inventory",
              Supplier: "master_data",
              Warehouse: "master_data",
              SkuMaster: "master_data",
            },
            module_labels: {
              trade: "交易履约",
              inventory: "库存台账",
              master_data: "基础档案",
            },
            actions: [],
            readonly_services: [],
            peers: [],
          },
          inbox: { open_count: 0, in_progress_count: 0, items: [] },
        },
        interactions: [],
      },
    })
  );
  const groups = root.querySelectorAll("[data-oo-entity-group]");
  assert.equal(groups.length, 3, "expected 3 module groups");
  assert.match(root.textContent, /交易履约/);
  assert.match(root.textContent, /库存台账/);
  assert.match(root.textContent, /基础档案/);
  const masterGroup = groups.find((g) => g.textContent.includes("基础档案"));
  assert.ok(masterGroup, "expected 基础档案 group");
  assert.equal(masterGroup.querySelector(".oo-collapse-body").style.display, "none", "master-only module group should start collapsed");
  const tradeGroup = groups.find((g) => g.textContent.includes("交易履约"));
  assert.equal(tradeGroup.querySelector(".oo-collapse-body").style.display, "", "document module group should start expanded");

  // Case 2: Large ontology (>8 entities, no modules) falls back to grouping by kind (document / ledger / master)
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "role",
        card_id: "card_role_kind",
        ontology: "flat_large",
        session_id: "s_mod_2",
        mode: "live",
        clock_now: "2026-12-23T10:00:00Z",
        actor: { actor_id: "human:mgr", role: "OpsMgr", rls_tags: {} },
        title: "运营总监工作台",
        payload: {
          role: "OpsMgr",
          sop_handbook: [],
          shortcuts: {
            entities: ["D1", "D2", "D3", "D4", "L1", "L2", "M1", "M2", "M3"],
            entity_labels: { D1: "单1", D2: "单2", D3: "单3", D4: "单4", L1: "账1", L2: "账2", M1: "档1", M2: "档2", M3: "档3" },
            entity_kinds: { D1: "document", D2: "document", D3: "document", D4: "document", L1: "ledger", L2: "ledger", M1: "master", M2: "master", M3: "master" },
            entity_modules: {},
            module_labels: {},
            actions: [],
            readonly_services: [],
            peers: [],
          },
          inbox: { open_count: 0, in_progress_count: 0, items: [] },
        },
        interactions: [],
      },
    })
  );
  const kindGroups = root.querySelectorAll("[data-oo-entity-group]");
  assert.equal(kindGroups.length, 3, "expected document / ledger / master groups");
  assert.match(root.textContent, /业务单据/);
  assert.match(root.textContent, /台账余额/);
  assert.match(root.textContent, /基础档案/);
  const masterKindGroup = kindGroups.find((g) => g.textContent.includes("基础档案"));
  assert.equal(masterKindGroup.querySelector(".oo-collapse-body").style.display, "none", "master kind group should start collapsed");
});

test("Round v4 M2 UI ratchets: per-session focus_seq zero stuck switching, quantity_tons tax-inclusive sum & accepted quick-approve", async () => {
  const { doc, root } = createFakeDoc();
  const calls = [];
  const ctrl = createM0CardController({
    root,
    doc,
    bridge: {
      canSendMessage: () => false,
      callServerTool: async (req) => {
        calls.push(req);
        return wrapToolResult({ ok: true });
      },
    },
  });

  // 1. P0-5: Switching from Session A (focus_seq=65) -> Session B (focus_seq=71) -> back to Session A (focus_seq=65)
  //    MUST render Session A cleanly and clear loading banner (NEVER drop due to global focus_seq!)
  ctrl.applyToolResult(
    wrapToolResult({
      focus_seq: 65,
      switcher_mode: "directory",
      sessions: [
        { session_id: "s_a", ontology: "newmat", role: "ClerkA", display_name: "陆景行", mode: "live", world_id: "live" },
        { session_id: "s_b", ontology: "newmat", role: "BuyerB", display_name: "沈明哲", mode: "live", world_id: "live" },
      ],
      card: {
        schema: "oo.card/v1",
        card_type: "entity",
        card_id: "c_a_detail",
        ontology: "newmat",
        session_id: "s_a",
        mode: "live",
        clock_now: "2026-12-23T10:00:00Z",
        actor: { actor_id: "a:1", display_name: "陆景行", role: "ClerkA", rls_tags: {} },
        title: "采购单详情 · RPO-1",
        payload: { view: "detail", entity_type: "RPO", primary_key: "RPO-1", primary_key_field: "oid", item: { oid: "RPO-1" }, available_actions: [] },
        interactions: [],
      },
    })
  );
  assert.match(root.textContent, /陆景行/);
  assert.ok(root.querySelector('[data-oo-switcher-toggle="1"]'), "directory switcher must mount in workbench");

  ctrl.applyToolResult(
    wrapToolResult({
      focus_seq: 71,
      switcher_mode: "directory",
      card: {
        schema: "oo.card/v1",
        card_type: "role",
        card_id: "c_b_role",
        ontology: "newmat",
        session_id: "s_b",
        mode: "live",
        clock_now: "2026-12-23T10:01:00Z",
        actor: { actor_id: "b:1", display_name: "沈明哲", role: "BuyerB", rls_tags: {} },
        title: "沈明哲 · 采购工作台",
        payload: { role: { name: "BuyerB", display_name: "采购专员", sops: [] }, inbox: { open_count: 0, in_progress_count: 0, items: [] }, shortcuts: { write_ops: [], readonly_ops: [], entities: [] } },
        interactions: [],
      },
    })
  );
  assert.match(root.textContent, /沈明哲/);

  // Simulate host tool-input loading banner then switching back to Session A (older global focus_seq=65!)
  ctrl.setLoading("正在加载业务卡片...");
  ctrl.applyToolResult(
    wrapToolResult({
      focus_seq: 65,
      switcher_mode: "directory",
      card: {
        schema: "oo.card/v1",
        card_type: "entity",
        card_id: "c_a_detail",
        ontology: "newmat",
        session_id: "s_a",
        mode: "live",
        clock_now: "2026-12-23T10:00:00Z",
        actor: { actor_id: "a:1", display_name: "陆景行", role: "ClerkA", rls_tags: {} },
        title: "采购单详情 · RPO-1",
        payload: { view: "detail", entity_type: "RPO", primary_key: "RPO-1", primary_key_field: "oid", item: { oid: "RPO-1" }, available_actions: [] },
        interactions: [],
      },
    })
  );
  assert.equal(ctrl.state.currentCard.session_id, "s_a", "must switch back to Session A without focus_seq drop");
  assert.doesNotMatch(root.textContent, /正在加载业务卡片/, "loading banner must clear cleanly");

  // 2. P1-10: quantity_tons * processing_unit_price + tax_rate computes exact ¥320,740.31 (NOT halved!)
  ctrl.applyToolResult(
    wrapToolResult({
      focus_seq: 72,
      card: {
        schema: "oo.card/v1",
        card_type: "service",
        card_id: "c_sub_lines",
        ontology: "newmat",
        session_id: "s_a",
        mode: "live",
        clock_now: "2026-12-23T10:02:00Z",
        actor: { actor_id: "a:1", display_name: "顾思远", role: "Planner", rls_tags: {} },
        title: "修正明细并重提外委接单",
        payload: {
          phase: "form",
          target: { name: "SubcontractSvc.resubmit", readonly: false, description: "重提外委单" },
          input_schema: {
            type: "object",
            properties: {
              lines: { type: "array", description: "委外加工明细", items: { $ref: "#/$defs/SubLine" } },
            },
            required: ["lines"],
            $defs: {
              SubLine: {
                type: "object",
                properties: {
                  quantity_tons: { type: "string", format: "decimal", description: "加工数量（吨）" },
                  processing_unit_price: { type: "string", format: "decimal", description: "含加工单价（元/吨）" },
                  tax_rate: { type: "string", format: "decimal", description: "税率" },
                },
                required: ["quantity_tons", "processing_unit_price", "tax_rate"],
              },
            },
          },
          params: {
            lines: [
              { quantity_tons: "10.00", processing_unit_price: "20000.00", tax_rate: "0.06" },
              { quantity_tons: "2.00", processing_unit_price: "40000.00", tax_rate: "0.06" },
              { quantity_tons: "1.00", processing_unit_price: "23703.30", tax_rate: "0.01" },
            ],
          },
        },
        interactions: [],
      },
    })
  );
  const subEditor = root.querySelector('[data-oo-line-editor="lines"]');
  assert.ok(subEditor);
  assert.ok(subEditor.textContent.includes("不含税合计：¥303,703.30"), subEditor.textContent);
  assert.ok(subEditor.textContent.includes("价税合计：¥320,740.33") || subEditor.textContent.includes("价税合计：¥320,740.3"), subEditor.textContent);

  // 3. P1-10: Mailbox workitem with `accepted: boolean` renders ⚡ 一键同意 and submits { accepted: true }
  ctrl.applyToolResult(
    wrapToolResult({
      focus_seq: 73,
      card: {
        schema: "oo.card/v1",
        card_type: "mailbox",
        card_id: "c_mb_accept",
        ontology: "newmat",
        session_id: "s_mb",
        mode: "live",
        clock_now: "2026-12-23T10:03:00Z",
        actor: { actor_id: "sub:1", display_name: "吴厂长", role: "SubcontractorPortal", rls_tags: {} },
        title: "外委接单收件箱",
        payload: {
          inbox: {
            open_count: 1,
            in_progress_count: 0,
            items: [
              {
                item_id: "WI-SUB-1",
                status: "OPEN",
                summary: "确认外委加工接单",
                payload: { order_id: "SUB-1" },
                result_schema: { type: "object", properties: { accepted: { type: "boolean" } }, required: ["accepted"] },
                actions: [{ id: "st_acc", label: "认领开始", style: "primary", execution: { tool: "work_items", params: { session_id: "s_mb", op: "start", item_id: "WI-SUB-1" } } }],
              },
            ],
          },
          history: { count: 0, items: [] },
        },
        interactions: [],
      },
    })
  );
  const accBtn = root.querySelector('[data-oo-quick-approve="WI-SUB-1"]');
  assert.ok(accBtn, "accepted boolean schema must expose ⚡ 一键同意");
  await accBtn.dispatch("click");
  const compCall = calls.find((c) => c.arguments && c.arguments.op === "complete");
  assert.ok(compCall);
  assert.deepEqual(compCall.arguments.result_payload, { accepted: true });
});

test("Identity Switcher browseability: shows zero-actor roles directly, loads target ontology roster on switch, and surfaces directory error", async () => {
  const { doc, root } = createFakeDoc();
  const calls = [];
  let failDirectory = false;
  const bridge = {
    canSendMessage: () => true,
    callServerTool: async (req) => {
      calls.push(req);
      if (req.name === "world_ops" && req.arguments.op === "identity_directory") {
        if (failDirectory) {
          return {
            structuredContent: { ok: false, error: "INVALID_PARAMS", message: "stale server" },
            content: [{ type: "text", text: JSON.stringify({ ok: false, error: "INVALID_PARAMS", message: "stale server" }) }],
            isError: true,
          };
        }
        if (req.arguments.session_id === "s_fac") {
          return wrapToolResult({
            switcher_mode: "directory",
            roster: {
              ontology: "facility_repair",
              ontology_label: "园区设施报修",
              mode: "live",
              world_id: "live",
              internal_roles: [
                {
                  role: "DispatcherRole",
                  role_label: "物业调度员",
                  surface: "role",
                  pool_pending: 0,
                  total_pending: 0,
                  actors: [],
                  default_actor: { actor_id: "m0:DispatcherRole", display_name: "物业调度员（通用视角）", role: "DispatcherRole", role_label: "物业调度员", surface: "role", rls_tags: {}, personal_pending: 0, is_default: true },
                },
              ],
              external_organs: [],
            },
          });
        }
        return wrapToolResult({
          switcher_mode: "directory",
          roster: {
            ontology: "huaxia_erp",
            ontology_label: "华夏进销存",
            mode: "live",
            world_id: "live",
            internal_roles: [
              {
                role: "OperationsManager",
                role_label: "运营主管",
                surface: "role",
                pool_pending: 0,
                total_pending: 0,
                actors: [{ actor_id: "human:ops_chen", display_name: "陈主管", role: "OperationsManager", role_label: "运营主管", surface: "role", rls_tags: {}, personal_pending: 0, is_default: false }],
                default_actor: { actor_id: "m0:OperationsManager", display_name: "运营主管（通用视角）", role: "OperationsManager", role_label: "运营主管", surface: "role", rls_tags: {}, personal_pending: 0, is_default: true },
              },
              {
                role: "WarehouseKeeper",
                role_label: "仓库管理员",
                surface: "role",
                pool_pending: 0,
                total_pending: 0,
                actors: [],
                default_actor: { actor_id: "m0:WarehouseKeeper", display_name: "仓库管理员（通用视角）", role: "WarehouseKeeper", role_label: "仓库管理员", surface: "role", rls_tags: {}, personal_pending: 0, is_default: true },
              },
            ],
            external_organs: [],
          },
        });
      }
      return wrapToolResult({ ok: true, data: {} });
    },
  };
  const ctrl = createM0CardController({ root, doc, bridge });
  ctrl.applyToolResult(
    wrapToolResult({
      switcher_mode: "directory",
      sessions: [
        { session_id: "s_ops", ontology: "huaxia_erp", ontology_label: "华夏进销存", role: "OperationsManager", role_label: "运营主管", surface: "role", actor_id: "human:ops_chen", display_name: "陈主管", mode: "live", world_id: "live" },
        { session_id: "s_fac", ontology: "facility_repair", ontology_label: "园区设施报修", role: "DispatcherRole", role_label: "物业调度员", surface: "role", actor_id: "human:ldh", display_name: "刘德华", mode: "live", world_id: "live" },
      ],
      card: {
        schema: "oo.card/v1", card_type: "role", card_id: "c_browse", ontology: "huaxia_erp", session_id: "s_ops", mode: "live",
        clock_now: "2026-12-23T06:00:00Z", actor: { actor_id: "human:ops_chen", display_name: "陈主管", role: "OperationsManager", rls_tags: {} },
        title: "运营主管 · 上岗工作台", payload: { role: { name: "OperationsManager", sops: [] }, inbox: { open_count: 0, items: [] }, shortcuts: { write_ops: [], readonly_ops: [], entities: [] } }, interactions: [],
      },
    })
  );

  // 1. Opening switcher fetches roster and renders zero-actor role (仓库管理员) directly under 内部岗位
  await root.querySelector('[data-oo-switcher-toggle="1"]').dispatch("click");
  await new Promise((r) => setTimeout(r, 0));
  const pop1 = root.querySelector('[data-oo-switcher-popover="1"]').textContent;
  assert.match(pop1, /运营主管（1 人）/);
  assert.match(pop1, /仓库管理员（通用岗位）/);
  assert.match(pop1, /仓库管理员（通用视角）/);

  // 2. Switching 业务 dropdown loads target ontology roster immediately
  const ontoSel = root.querySelector('[data-oo-switcher-ontology="1"]');
  ontoSel.value = "facility_repair";
  await ontoSel.dispatch("change");
  await new Promise((r) => setTimeout(r, 0));
  assert.ok(calls.some((c) => c.name === "world_ops" && c.arguments.op === "identity_directory" && c.arguments.session_id === "s_fac"));
  const pop2 = root.querySelector('[data-oo-switcher-popover="1"]').textContent;
  assert.match(pop2, /物业调度员（通用岗位）/);

  // 3. When backend rejects identity_directory (stale server), visible Chinese notice is shown instead of silent blank
  failDirectory = true;
  ctrl.state.identityRoster = null;
  ctrl.state._switcherOpen = false;
  await root.querySelector('[data-oo-switcher-toggle="1"]').dispatch("click");
  await new Promise((r) => setTimeout(r, 0));
  const errEl = root.querySelector('[data-oo-switcher-error="1"]');
  assert.ok(errEl, "expected visible warning when identity_directory fails");
  assert.match(errEl.textContent, /未能拉取完整岗位与人员名录/);
});

test("Tutorial 3 & 6 UI parity: Public Reception Portal (surface='public') & AI Digital Employee (🤖 数字员工) in Switcher", async () => {
  const { doc, root } = createFakeDoc();
  const calls = [];
  const bridge = {
    canSendMessage: () => false,
    callServerTool: async (req) => {
      calls.push(req);
      if (req.name === "world_ops" && req.arguments.op === "identity_directory") {
        return wrapToolResult({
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
                pool_pending: 1,
                total_pending: 1,
                actors: [
                  { actor_id: "human:ldh", display_name: "刘德华", actor_type: "human", role: "DispatcherRole", role_label: "物业调度员", surface: "role", rls_tags: {}, personal_pending: 0, is_default: false },
                  { actor_id: "agent:xing", display_name: "小星·AI调度员", actor_type: "agent", role: "DispatcherRole", role_label: "物业调度员", surface: "role", rls_tags: {}, personal_pending: 1, is_default: false },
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
        });
      }
      if (req.name === "open_session" && req.arguments.surface === "public") {
        return wrapToolResult({
          card: {
            schema: "oo.card/v1",
            card_type: "role",
            card_id: "card_pub_desk",
            ontology: "park_repair",
            session_id: "s_pub_1",
            mode: "live",
            clock_now: "2026-12-24T06:00:00Z",
            actor: { actor_id: "guest:ReceptionDeskRole", display_name: "外部接待岗", role: "__public__", rls_tags: {} },
            title: "星光园区设施报修 · 外部接待岗",
            payload: {
              role: { name: "外部接待岗", public: true, description: "对外接待窗口", sops: [{ name: "receive", trigger: "收到租户报修", instructions: "先查商铺再建单" }] },
              inbox: { open_count: 0, items: [] },
              shortcuts: {
                write_ops: [{ name: "RepairService.create_ticket", description: "受理新报修并创建待处理工单" }],
                readonly_ops: [{ service: "PublicParkPortalService", operation: "list_active_shops", description: "查询当前可报修的在册商铺列表" }],
                entities: [],
              },
            },
            interactions: [],
          },
        });
      }
      return wrapToolResult({ ok: true, data: {} });
    },
  };

  const ctrl = createM0CardController({ root, doc, bridge });
  ctrl.applyToolResult(
    wrapToolResult({
      switcher_mode: "directory",
      sessions: [
        { session_id: "s_disp", ontology: "park_repair", ontology_label: "星光园区设施报修", role: "DispatcherRole", role_label: "物业调度员", surface: "role", actor_id: "human:ldh", display_name: "刘德华", mode: "live", world_id: "live" },
      ],
      card: {
        schema: "oo.card/v1", card_type: "role", card_id: "c_disp", ontology: "park_repair", session_id: "s_disp", mode: "live",
        clock_now: "2026-12-24T06:00:00Z", actor: { actor_id: "human:ldh", display_name: "刘德华", role: "DispatcherRole", rls_tags: {} },
        title: "物业调度员 · 上岗工作台", payload: { role: { name: "DispatcherRole", sops: [] }, inbox: { open_count: 0, items: [] }, shortcuts: { write_ops: [], readonly_ops: [], entities: [] } }, interactions: [],
      },
    })
  );

  // Open switcher popover -> verify 🤖 AI Digital Employee badge AND 对外公开窗口 section!
  await root.querySelector('[data-oo-switcher-toggle="1"]').dispatch("click");
  await new Promise((r) => setTimeout(r, 0));
  const popText = root.querySelector('[data-oo-switcher-popover="1"]').textContent;
  assert.match(popText, /🤖 小星·AI调度员/);
  assert.match(popText, /数字员工/);
  assert.match(popText, /对外公开窗口/);
  assert.match(popText, /🌐 外部接待岗（对外公开窗口）/);

  // Click Public Reception Desk -> activates open_session(surface='public', role='ReceptionDeskRole') and renders non-empty public card!
  const pubRow = root.querySelector('[data-oo-switcher-item="guest:ReceptionDeskRole"]');
  assert.ok(pubRow, "expected clickable public reception portal row in switcher");
  await pubRow.dispatch("click");
  await new Promise((r) => setTimeout(r, 0));
  const openPubCall = calls.find((c) => c.name === "open_session" && c.arguments.surface === "public");
  assert.ok(openPubCall, "expected open_session call with surface='public'");
  assert.equal(openPubCall.arguments.role, "ReceptionDeskRole");
  assert.match(root.textContent, /受理新报修并创建待处理工单/);
  assert.match(root.textContent, /查询当前可报修的在册商铺列表/);
});

test("Round v5 UI ratchets: persistent 🤖 数字员工 badge, public portal write subtitle/placeholder, readonly return_choice_labels, switcher auto-close & narrow table CSS", async () => {
  const { doc, root } = createFakeDoc();
  const bridge = { canSendMessage: () => false, callServerTool: async () => wrapToolResult({}) };
  const ctrl = createM0CardController({ root, doc, bridge });

  // 1. Digital employee (actor_type='agent') shows 🤖 + 数字员工 persistently in top bar AND subbar even with switcher closed
  ctrl.applyToolResult(
    wrapToolResult({
      switcher_mode: "directory",
      sessions: [
        { session_id: "s_ai", ontology: "biolab_ops", ontology_label: "星链生物共享实验室运营", role: "LabCoordinatorRole", role_label: "实验室排班协调岗", surface: "role", actor_id: "agent:xiaoxing", actor_type: "agent", display_name: "实验室智能排班员小星", mode: "live", world_id: "live" },
        { session_id: "s_pub", ontology: "biolab_ops", ontology_label: "星链生物共享实验室运营", role: "__public__", role_label: "外部科研客户预约窗口", surface: "public", actor_id: "guest:portal", actor_type: "human", display_name: "外部科研客户预约窗口", mode: "live", world_id: "live" },
      ],
      card: {
        schema: "oo.card/v1", card_type: "role", card_id: "c_ai_1", ontology: "biolab_ops", session_id: "s_ai", mode: "live",
        clock_now: "2026-12-24T10:00:00Z",
        actor: { actor_id: "agent:xiaoxing", actor_type: "agent", display_name: "实验室智能排班员小星", role: "LabCoordinatorRole", rls_tags: { region_tag: "shanghai" } },
        title: "实验室排班协调岗 · 上岗工作台",
        payload: { role: { name: "LabCoordinatorRole", sops: [] }, inbox: { open_count: 0, items: [] }, shortcuts: { write_ops: [], readonly_ops: [], entities: [] } },
        interactions: [],
      },
    })
  );
  assert.match(root.querySelector(".oo-switcher-bar").textContent, /🤖/);
  assert.match(root.querySelector(".oo-switcher-bar").textContent, /数字员工/);
  assert.match(root.querySelector(".oo-subbar").textContent, /🤖 数字员工/);
  assert.match(root.querySelector(".oo-actor-chip").textContent, /🤖/);

  // 2. Open switcher popover, then cross-session switch to public portal auto-closes switcher & uses non-readonly subtitle
  await root.querySelector('[data-oo-switcher-toggle="1"]').dispatch("click");
  assert.equal(ctrl.state._switcherOpen, true);
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1", card_type: "role", card_id: "c_pub_1", ontology: "biolab_ops", session_id: "s_pub", mode: "live",
        clock_now: "2026-12-24T10:00:00Z",
        actor: { actor_id: "guest:portal", display_name: "公开服务台", role: "__public__", rls_tags: {} },
        title: "星链生物共享实验室运营 · 公开服务台",
        payload: {
          ontology_label: "星链生物共享实验室运营",
          role_labels: { __public__: "公开服务台" },
          role: { name: "公开服务台", public: true, sops: [] },
          inbox: { open_count: 0, items: [] },
          shortcuts: {
            write_ops: [{ name: "BookingService.submit_booking", description: "提交共享仪器预约单", input_schema: { type: "object", required: ["client"], properties: { client: { type: "string", description: "科研客户单位", "x-oo-ref-entity": "ClientOrg", "x-oo-options": [] } } } }],
            readonly_ops: [],
            entities: [],
          },
        },
        interactions: [],
      },
    })
  );
  assert.equal(ctrl.state._switcherOpen, false, "Cross-session switch must auto-close identity switcher popover");
  assert.match(root.querySelector(".oo-subbar").textContent, /对外公开服务窗口/);
  assert.doesNotMatch(root.querySelector(".oo-subbar").textContent, /只读公开信息查询/);

  // 3. Public form empty Ref placeholder must NOT tell guests to register master records
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1", card_type: "service", card_id: "c_pub_form", ontology: "biolab_ops", session_id: "s_pub", mode: "live",
        clock_now: "2026-12-24T10:00:00Z",
        actor: { actor_id: "guest:portal", display_name: "公开服务台", role: "__public__", rls_tags: {} },
        title: "填写表单 · 提交共享仪器预约单",
        payload: {
          phase: "form",
          target: { name: "BookingService.submit_booking", kind: "service_op", readonly: false, description: "提交共享仪器预约单" },
          params: {},
          input_schema: {
            type: "object",
            required: ["client"],
            properties: {
              client: { type: "string", description: "科研客户单位", "x-oo-ref-entity": "ClientOrg", "x-oo-options": [] },
            },
          },
        },
        interactions: [],
      },
    })
  );
  const clientInput = root.querySelector('[data-oo-field="client"]');
  assert.ok(clientInput);
  assert.doesNotMatch(clientInput.placeholder, /请先登记对应记录/);
  assert.match(clientInput.placeholder, /公开查询/);

  // 4. Readonly service card translates return_choice_labels (cryo_em -> 冷冻电镜, calibrated -> 已校准)
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1", card_type: "service", card_id: "c_ro_1", ontology: "biolab_ops", session_id: "s_pub", mode: "live",
        clock_now: "2026-12-24T10:00:00Z",
        actor: { actor_id: "guest:portal", display_name: "外部科研客户预约窗口", role: "__public__", rls_tags: {} },
        title: "只读查询 · 公开查询仪器",
        payload: {
          phase: "readonly_result",
          target: { name: "PubCatalog.list_insts", kind: "service_op", readonly: true, description: "公开查询仪器" },
          params: {},
          return_field_labels: { inst_id: "仪器编号", category: "仪器类别", calibration_status: "校准状态" },
          return_choice_labels: { category: { cryo_em: "冷冻电镜" }, calibration_status: { calibrated: "已校准" } },
          return_value: [{ inst_id: "INST-01", category: "cryo_em", calibration_status: "calibrated" }],
        },
        interactions: [],
      },
    })
  );
  const bodyTxt = root.querySelector(".oo-body").textContent;
  assert.match(bodyTxt, /冷冻电镜/);
  assert.match(bodyTxt, /已校准/);
  assert.doesNotMatch(bodyTxt, /cryo_em/);
  assert.doesNotMatch(bodyTxt, /calibrated/);

  // 5. styles.css enforces width: max-content on .oo-table so narrow sidebars scroll horizontally instead of clipping numbers
  const { readFileSync } = await import("node:fs");
  const cssText = readFileSync(new URL("../src/styles.css", import.meta.url), "utf8");
  assert.match(cssText, /\.oo-table\s*\{[^}]*width:\s*max-content/s);
});

test("Round v6 M2 UI ratchets: wide diff wrap, sole Ref auto-select, breadcrumb commit purge & collapse, hidden raw JSON/run_id, top SOP banner & sandbox reset", async () => {
  const { doc, root } = createFakeDoc();
  const calls = [];
  const bridge = {
    canSendMessage: () => true,
    sendMessage: async () => {},
    callServerTool: async (req) => {
      calls.push(req);
      if (req.name === "world_ops" && req.arguments.op === "reset_sandbox") {
        return wrapToolResult({
          session_id: req.arguments.session_id,
          reset: true,
          mode: "sandbox",
          card: {
            schema: "oo.card/v1",
            card_type: "role",
            card_id: "card_role_reset",
            ontology: "coffee_demo",
            session_id: req.arguments.session_id,
            mode: "sandbox",
            clock_now: "2026-12-26T09:00:00Z",
            actor: { actor_id: "human:barista_1", display_name: "小晴", role: "BaristaRole", rls_tags: {} },
            title: "咖啡师 · 上岗工作台",
            payload: {
              ontology_label: "精品咖啡门店",
              role: { sops: [{ name: "sop_order", trigger: "点单出杯规范", instructions: "核对饮品口味后先预演再确认提交，切勿重复扣款。" }] },
              inbox: { open_count: 0, in_progress_count: 0, items: [] },
              shortcuts: { entities: [], write_ops: [], readonly_ops: [] },
            },
            interactions: [],
          },
        });
      }
      return wrapToolResult({ ok: true });
    },
  };
  const ctrl = createM0CardController({ root, doc, bridge });

  // 1. Role workbench (sandbox): top SOP banner before shortcuts, NO '原始数据' button by default, has '🧹 重置沙盘'
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "role",
        card_id: "card_role_1",
        ontology: "coffee_demo",
        session_id: "s_sb_1",
        mode: "sandbox",
        clock_now: "2026-12-26T08:00:00Z",
        actor: { actor_id: "human:barista_1", display_name: "小晴", role: "BaristaRole", rls_tags: {} },
        title: "咖啡师 · 上岗工作台",
        payload: {
          ontology_label: "精品咖啡门店",
          role: { sops: [{ name: "sop_order", trigger: "点单出杯规范", instructions: "核对饮品口味后先预演再确认提交，切勿重复扣款。" }] },
          inbox: { open_count: 0, in_progress_count: 0, items: [] },
          shortcuts: {
            entities: ["CashRegister"],
            entity_labels: { CashRegister: "门店收银台" },
            entity_counts: { CashRegister: 1 },
            write_ops: [{ name: "ShopService.take_order", description: "受理顾客点单", input_schema: { type: "object", properties: {} } }],
            readonly_ops: [],
          },
        },
        interactions: [],
      },
    })
  );
  const bodyEl = root.querySelector(".oo-body");
  assert.ok(bodyEl.firstChild && bodyEl.firstChild.className.includes("oo-sop-banner"), "SOP banner must appear prominently at the top of Role workbench");
  assert.match(bodyEl.firstChild.textContent, /点单出杯规范/);
  assert.ok(!root.querySelectorAll("button").some((b) => b.textContent === "原始数据"), "Raw JSON debug button must be hidden by default");
  const resetBtn = root.querySelector('[data-oo-reset-sandbox="1"]');
  assert.ok(resetBtn, "Sandbox mode must expose 🧹 重置沙盘 button");
  await resetBtn.dispatch("click");
  const confirmResetBtn = root.querySelector('[data-oo-confirm-reset-sandbox="1"]');
  assert.ok(confirmResetBtn, "Clicking 重置沙盘 must show inline confirmation button");
  await confirmResetBtn.dispatch("click");
  assert.ok(calls.some((c) => c.name === "world_ops" && c.arguments.op === "reset_sandbox" && c.arguments.session_id === "s_sb_1"));

  // 2. Sole candidate auto-selected for required Ref, optional Ref stays blank, empty Ref uses natural Chinese wording
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "service",
        card_id: "card_form_ref",
        ontology: "coffee_demo",
        session_id: "s_sb_1",
        mode: "sandbox",
        clock_now: "2026-12-26T08:05:00Z",
        actor: { actor_id: "human:barista_1", display_name: "小晴", role: "BaristaRole", rls_tags: {} },
        title: "填写表单 · 受理顾客点单",
        payload: {
          phase: "form",
          target: { name: "ShopService.take_order", description: "受理顾客点单", readonly: false },
          params: {},
          input_schema: {
            type: "object",
            required: ["register_id", "coupon_id"],
            properties: {
              register_id: {
                type: "string",
                description: "收银台",
                "x-oo-ref-entity": "CashRegister",
                "x-oo-options": [{ value: "REG-001", label: "前厅收银台 (REG-001)" }],
              },
              backup_register_id: {
                type: "string",
                description: "备用收银台",
                "x-oo-ref-entity": "CashRegister",
                "x-oo-options": [{ value: "REG-001", label: "前厅收银台 (REG-001)" }],
              },
              coupon_id: {
                type: "string",
                description: "优惠券",
                "x-oo-ref-entity": "Coupon",
                "x-oo-options": [],
              },
            },
          },
        },
        interactions: [],
      },
    })
  );
  const regSel = root.querySelector('[data-oo-field="register_id"]');
  assert.equal(regSel.value, "REG-001", "Required Ref with exactly 1 candidate must auto-select it");
  assert.equal(regSel.children.length, 1, "Auto-selected sole Ref should not prepend '-- 请选择 --'");
  const backupSel = root.querySelector('[data-oo-field="backup_register_id"]');
  assert.equal(backupSel.value, "", "Optional Ref must keep blank '-- 请选择 --' option");
  const couponInp = root.querySelector('[data-oo-field="coupon_id"]');
  assert.doesNotMatch(couponInp.placeholder, /暂无可选对象/);
  assert.match(couponInp.placeholder, /当前暂无可用的/);

  // 3. Dry-run preview -> committed purges stale dry_run_preview & form from breadcrumbs, hides run_id, wraps diff cells
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "service",
        card_id: "card_dry_1",
        ontology: "coffee_demo",
        session_id: "s_sb_1",
        mode: "sandbox",
        clock_now: "2026-12-26T08:06:00Z",
        actor: { actor_id: "human:barista_1", display_name: "小晴", role: "BaristaRole", rls_tags: {} },
        title: "变更预演 · 受理顾客点单",
        payload: {
          phase: "dry_run_preview",
          target: { name: "ShopService.take_order", description: "受理顾客点单" },
          diffs: [{ op: "UPDATE", entity_type: "CashRegister", entity_label: "门店收银台", entity_id: "REG-001", changes: [{ field: "cash_balance", label: "现金余额", before: "100.00", after: "132.00" }] }],
        },
        interactions: [{ id: "commit_take_order", label: "确认提交执行", style: "primary", execution: { tool: "invoke_action", params: {} } }],
      },
    })
  );
  assert.ok(root.querySelector(".oo-table-diff"), "Diff table must carry oo-table-diff for wide-screen wrapping");
  assert.ok(root.querySelector(".oo-diff-cell"), "Diff value cell must carry oo-diff-cell to prevent clipping");

  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "service",
        card_id: "card_committed_1",
        ontology: "coffee_demo",
        session_id: "s_sb_1",
        mode: "live",
        clock_now: "2026-12-26T08:07:00Z",
        actor: { actor_id: "human:barista_1", display_name: "小晴", role: "BaristaRole", rls_tags: {} },
        title: "执行成功 · 受理顾客点单",
        payload: { phase: "committed", run_id: "run_secret_999", invariants_passed: true, target: { name: "ShopService.take_order", description: "受理顾客点单" } },
        interactions: [],
      },
    })
  );
  assert.ok(
    !ctrl.state.history.some((h) => h.card_type === "service" && (h.payload?.phase === "dry_run_preview" || h.payload?.phase === "form")),
    "Committed card must purge expired dry_run_preview and form frames from history stack"
  );
  assert.doesNotMatch(root.textContent, /run_secret_999/, "Internal run_id must be hidden from business users by default");
  assert.ok(!root.querySelector('[data-oo-reset-sandbox="1"]'), "Live mode card must NOT render 重置沙盘 button");

  // Debug opt-in re-exposes 原始数据 & 流水号 for developers
  ctrl.setHostOptions({ showDebugTools: true });
  assert.ok(root.querySelectorAll("button").some((b) => b.textContent === "原始数据"));
  assert.match(root.textContent, /run_secret_999/);

  // 4. Long breadcrumb trail (>4 ancestors) collapses middle crumbs with ellipsis
  ctrl.setHostOptions({ showDebugTools: false });
  for (let i = 1; i <= 6; i++) {
    ctrl.applyToolResult(
      wrapToolResult({
        card: {
          schema: "oo.card/v1",
          card_type: "entity",
          card_id: `card_ent_${i}`,
          ontology: "coffee_demo",
          session_id: "s_sb_1",
          mode: "live",
          clock_now: "2026-12-26T08:10:00Z",
          actor: { actor_id: "human:barista_1", display_name: "小晴", role: "BaristaRole", rls_tags: {} },
          title: `单据 #${i}`,
          payload: { view: "detail", entity_type: "Order", primary_key_field: "id", primary_key: `O-${i}`, fields: [] },
          interactions: [],
        },
      })
    );
  }
  assert.ok(root.querySelector(".oo-crumb-ellipsis"), "Breadcrumbs longer than 4 ancestors must collapse middle crumbs");

  const { readFileSync } = await import("node:fs");
  const cssText = readFileSync(new URL("../src/styles.css", import.meta.url), "utf8");
  assert.match(cssText, /@media\s*\(min-width:\s*820px\)/);
  assert.match(cssText, /minmax\(340px,\s*1fr\)/);
  assert.match(cssText, /\.oo-diff-cell\s*\{[^}]*white-space:\s*normal/s);
  assert.match(cssText, /\.oo-pending-pill-neutral/);
});

test("Round v7 M2 P2 polish: neutral steady count pill vs pending bell, natural copy, snapshot reset wording & non-redundant back", async () => {
  const { doc, root } = createFakeDoc();
  const bridge = {
    canSendMessage: () => false,
    sendMessage: async () => {},
    callServerTool: async () => wrapToolResult({ ok: true }),
  };
  const ctrl = createM0CardController({ root, doc, bridge });

  // 1. Pending summary differentiates real pending bell (🔔) vs steady operational pill (📋)
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "role",
        card_id: "card_p2_home",
        ontology: "shop_demo",
        session_id: "s_p2",
        mode: "sandbox",
        clock_now: "2026-12-26T10:00:00Z",
        actor: { actor_id: "human:staff_1", display_name: "小晴", role: "StaffRole", rls_tags: {} },
        title: "店员 · 上岗工作台",
        payload: {
          ontology_label: "门店经营",
          role: { sops: [] },
          pending_summary: [
            { entity: "Order", entity_label: "订单", status: "PENDING", status_label: "待制作", count: 3, is_pending: true },
            { entity: "MenuItem", entity_label: "常备饮品", status: "ON_SALE", status_label: "在售", count: 6, is_pending: false },
          ],
          inbox: { open_count: 0, in_progress_count: 0, items: [] },
          shortcuts: { entities: [], write_ops: [], readonly_ops: [] },
        },
        interactions: [],
      },
    })
  );
  const pills = root.querySelectorAll(".oo-pending-pill");
  assert.equal(pills.length, 2);
  assert.match(pills[0].textContent, /^🔔 待制作订单：3 条$/);
  assert.ok(!pills[0].className.includes("oo-pending-pill-neutral"));
  assert.match(pills[1].textContent, /^📋 在售常备饮品：6 条$/);
  assert.ok(pills[1].className.includes("oo-pending-pill-neutral"));

  // Sandbox reset inline confirmation mentions syncing live snapshot
  const rBtn = root.querySelector('[data-oo-reset-sandbox="1"]');
  await rBtn.dispatch("click");
  assert.match(root.textContent, /恢复为当前正式库最新快照/);
  // Standalone workbench (canSendMessage=false) hides sync-to-chat button
  assert.doesNotMatch(root.textContent, /同步当前状态到对话/);

  // 2. Depth-1 form under Role home omits redundant 3rd '🏠 返回工作台' button
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "service",
        card_id: "card_p2_dry",
        ontology: "shop_demo",
        session_id: "s_p2",
        mode: "sandbox",
        clock_now: "2026-12-26T10:01:00Z",
        actor: { actor_id: "human:staff_1", display_name: "小晴", role: "StaffRole", rls_tags: {} },
        title: "变更预演 · 受理订单",
        payload: {
          phase: "dry_run_preview",
          target: { name: "Shop.take_order", description: "受理订单" },
          diffs: [{ op: "CREATE", entity_type: "Order", entity_label: "订单", entity_id: "O-1", changes: [{ field: "amount", label: "金额", before: null, after: "32.00" }] }],
        },
        interactions: [],
      },
    })
  );
  assert.match(root.textContent, /确认前核对/);
  assert.match(root.textContent, /变动明细（1 项）/);
  assert.ok(!root.querySelectorAll("button").some((b) => b.textContent.includes("返回工作台")), "Depth-1 child of home should not repeat 返回工作台 alongside ← 返回 & breadcrumb");
});

test("RFC-0010 Fractal WorldInstance switcher linked identities and slot bindings panel", async () => {
  const { doc, root } = createFakeDoc();
  const calls = [];
  const ctrl = createM0CardController({
    root,
    doc,
    bridge: {
      callServerTool: async ({ name, arguments: args }) => {
        calls.push({ name, args });
        if (name === "world_ops" && args.op === "list_bindings") {
          return wrapToolResult({
            world_uri: "world://org_alpha/default",
            declared_slots: [],
            count: 2,
            bindings: [
              {
                binding_id: "BND-001",
                host_world_uri: "world://org_alpha/default",
                slot_kind: "role",
                slot_name: "OperatorRole",
                bound_world_uri: "world://subject_pool/S-01",
                bound_display_name: "张明",
                bound_kind: "pooled_ontology",
                status: "active",
                rls_tags: { subject_id: "S-01" },
                contract_ref: "CTR-01",
              },
              {
                binding_id: "BND-002",
                host_world_uri: "world://org_alpha/default",
                slot_kind: "role",
                slot_name: "OperatorRole",
                bound_world_uri: "world://subject_pool/S-02",
                bound_display_name: "李华",
                bound_kind: "pooled_ontology",
                status: "pending",
                rls_tags: {},
              },
            ],
          });
        }
        if (name === "world_ops" && (args.op === "revoke_binding" || args.op === "accept_binding")) {
          return wrapToolResult({ binding: { binding_id: args.binding_id, status: args.op === "revoke_binding" ? "revoked" : "active" } });
        }
        return wrapToolResult({ ok: true });
      },
      canSendMessage: () => false,
    },
  });

  ctrl.applyToolResult(
    wrapToolResult({
      switcher_mode: "directory",
      sessions: [
        {
          session_id: "s_pool_s01",
          ontology: "subject_pool",
          ontology_label: "主体世界池",
          role: "SubjectRole",
          role_label: "个人主页",
          surface: "role",
          actor_id: "subject:S-01",
          external_identity: "world://subject_pool/S-01",
          display_name: "张明",
          mode: "live",
          world_id: "live",
        },
        {
          session_id: "s_org_s01",
          ontology: "org_alpha",
          ontology_label: "示范门店",
          role: "OperatorRole",
          role_label: "运营专员",
          surface: "role",
          actor_id: "world:subject_pool:S-01",
          external_identity: "world://subject_pool/S-01",
          display_name: "张明",
          mode: "live",
          world_id: "live",
        },
      ],
      card: {
        schema: "oo.card/v1",
        card_type: "role",
        card_id: "card_fractal_1",
        ontology: "subject_pool",
        session_id: "s_pool_s01",
        mode: "live",
        clock_now: "2026-12-27T08:00:00Z",
        actor: { actor_id: "subject:S-01", display_name: "张明", role: "SubjectRole", rls_tags: {} },
        title: "张明 · 个人主页",
        payload: { role: { sops: [] }, inbox: { items: [] }, shortcuts: { entities: [], write_ops: [], readonly_ops: [] } },
        interactions: [],
      },
    })
  );

  // 1. Top bar renders federated badge & slot bindings toggle button
  assert.match(root.textContent, /🌐 联邦主体/);
  const bindToggle = root.querySelector('[data-oo-bindings-toggle="1"]');
  assert.ok(bindToggle, "Expected 🔗 槽位绑定 button in directory mode");

  // 2. Opening switcher shows cross-world linked fractal identity jumping directly to 示范门店 · 运营专员
  const swToggle = root.querySelector('[data-oo-switcher-toggle="1"]');
  await swToggle.dispatch("click");
  assert.match(root.textContent, /关联世界身份（跨世界直达）/);
  assert.match(root.textContent, /示范门店 · 运营专员/);

  // 3. Opening bindings panel loads list_bindings and supports accept & revoke actions
  await bindToggle.dispatch("click");
  await new Promise((r) => setTimeout(r, 10));
  assert.ok(root.querySelector('[data-oo-bindings-panel="1"]'));
  assert.match(root.textContent, /槽位与在岗绑定管理/);
  assert.match(root.textContent, /对内进驻 · 内部岗位/);
  assert.match(root.textContent, /张明/);
  assert.match(root.textContent, /李华/);
  const revokeBtn = root.querySelectorAll("button").find((b) => b.textContent.trim() === "解除绑定");
  assert.ok(revokeBtn, "Expected 解除绑定 button on active binding");
  await revokeBtn.dispatch("click");
  await new Promise((r) => setTimeout(r, 10));
  assert.ok(
    calls.some((c) => c.name === "world_ops" && c.args.op === "revoke_binding" && c.args.binding_id === "BND-001"),
    "Clicking 解除绑定 must call world_ops(op='revoke_binding')"
  );

  // 4. Ratchet (DSH P1-2): Switching to a different session MUST close bindings drawer & clear stale linkedIdentities
  ctrl.applyToolResult(
    wrapToolResult({
      switcher_mode: "directory",
      sessions: [
        {
          session_id: "s_pool_li",
          ontology: "subject_pool",
          ontology_label: "主体世界池",
          role: "SubjectRole",
          role_label: "个人主页",
          surface: "role",
          actor_id: "subject:S-02",
          external_identity: "world://subject_pool/S-02",
          display_name: "李华",
          mode: "live",
          world_id: "live",
        },
      ],
      card: {
        schema: "oo.card/v1",
        card_type: "role",
        card_id: "card_fractal_li",
        ontology: "subject_pool",
        session_id: "s_pool_li",
        mode: "live",
        clock_now: "2026-12-27T08:05:00Z",
        actor: { actor_id: "subject:S-02", display_name: "李华", role: "SubjectRole", rls_tags: {} },
        title: "李华 · 个人主页",
        payload: { role: { sops: [] }, inbox: { items: [] }, shortcuts: { entities: [], write_ops: [], readonly_ops: [] } },
        interactions: [],
      },
    })
  );
  assert.equal(root.querySelector('[data-oo-bindings-panel="1"]'), null, "Bindings drawer must auto-close on cross-session switch");

  // 5. Ratchet (Meta-Auditor VETO #1): Committed card with synchronous outbox rejection renders amber warning & reconciled final result
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "service",
        card_id: "card_sync_reject_1",
        ontology: "org_alpha",
        session_id: "s_pool_li",
        mode: "live",
        clock_now: "2026-12-27T08:10:00Z",
        actor: { actor_id: "subject:S-02", display_name: "李华", role: "SubjectRole", rls_tags: {} },
        title: "对端拒收已处理 · 联动划款",
        subtitle: "对端明确拒收，在途资金已全额退回",
        payload: {
          phase: "committed",
          target: { name: "Svc.remit", kind: "service_op", readonly: false, description: "联动划款" },
          return_value: { "在途金额（元）": "88.00", "当前现金余额（元）": "805.00" },
          staged_outbox: [
            {
              call_id: "OB-1",
              service_name: "ExtSvc",
              service_label: "外部结算接口",
              operation: "credit",
              operation_label: "入账",
              outbox_status: "COMPLETED",
              outbox_result: {
                outcome: "rejected_compensated",
                rejected: true,
                summary: "对端明确拒收，在途资金已全额退回",
                details: { "清算状态": "拒收已退回", "退回后现金余额（元）": "893.00" },
              },
            },
          ],
          diffs: [],
          dispatched: [],
        },
        interactions: [],
      },
    })
  );
  assert.match(root.textContent, /同步联动回执：对端明确拒收，在途资金已全额退回/);
  assert.match(root.textContent, /同步联动最终结果（账本真实终态）/);
  assert.match(root.textContent, /893\.00/);
  assert.match(root.textContent, /初始提交快照（已由上方同步联动结果冲正\/更新）/);
});

test("RFC-0010 §4 Virtual Society Workbench: empty landing, multi-ontology registry instantiation & 1-click enter", async () => {
  const { doc, root } = createFakeDoc();
  const calls = [];
  let createdWorld = null;
  const bridge = {
    canSendMessage: () => false,
    async callServerTool(req) {
      calls.push(req);
      if (req.name === "world_ops" && req.arguments.op === "list_ontology_registry") {
        return wrapToolResult({
          count: 2,
          entries: [
            {
              ontology_id: "stdlib:order_to_cash",
              name: "std_order_to_cash",
              label: "标准销售订单履约",
              source: "stdlib",
              layer: "L1",
              category: "enterprise",
              description: "订单到收款标准业务蓝图",
              entity_count: 4,
              role_count: 2,
              has_runtime: false,
            },
            {
              ontology_id: "stdlib:inventory_ledger",
              name: "std_inventory_ledger",
              label: "标准库存台账",
              source: "stdlib",
              layer: "L1",
              category: "enterprise",
              description: "出入库库存台账蓝图",
              entity_count: 3,
              role_count: 1,
              has_runtime: false,
            },
          ],
        });
      }
      if (req.name === "world_ops" && req.arguments.op === "instantiate_world") {
        createdWorld = {
          instance_id: req.arguments.instance_id || "star_corp",
          world_uri: "world://star_corp/star_corp",
          display_name: req.arguments.display_name || "星河综合商贸",
          category: "enterprise",
          ontology_name: "star_corp",
          ontology_ids: req.arguments.ontology_ids,
          roles: [{ name: "OpsRole", label: "运营岗" }],
          unbound_requires: [],
        };
        return wrapToolResult({
          world: createdWorld,
          society: {
            society_id: "default",
            name: "默认虚拟社会",
            individual_hosts: [],
            individuals: [],
            enterprises: [createdWorld],
            institutions: [],
            bindings: [],
            revocations: [],
            counts: { individuals: 0, individual_hosts: 0, enterprises: 1, institutions: 0, active_bindings: 0 },
          },
          sessions: [],
        });
      }
      if (req.name === "world_ops" && req.arguments.op === "open_society_world") {
        return wrapToolResult({
          session_id: "s_star_1",
          sessions: [
            {
              session_id: "s_star_1",
              ontology: "star_corp",
              ontology_label: "星河综合商贸",
              instance_label: "星河综合商贸",
              role: "OpsRole",
              role_label: "运营岗",
              surface: "role",
              actor_id: "human:ops_default",
              display_name: "默认运营岗",
              mode: "live",
              world_id: "live:star_corp",
            },
          ],
          society: {
            society_id: "default",
            name: "默认虚拟社会",
            individual_hosts: [],
            individuals: [],
            enterprises: [createdWorld],
            institutions: [],
            bindings: [],
            revocations: [],
            counts: { individuals: 0, individual_hosts: 0, enterprises: 1, institutions: 0, active_bindings: 0 },
          },
          card: {
            schema: "oo.card/v1",
            card_type: "role",
            card_id: "card_star_1",
            ontology: "star_corp",
            session_id: "s_star_1",
            mode: "live",
            clock_now: "2026-12-27T10:00:00Z",
            actor: { actor_id: "human:ops_default", display_name: "默认运营岗", role: "OpsRole", rls_tags: {} },
            title: "运营岗 · 上岗工作台",
            payload: { ontology_label: "星河综合商贸", role: { sops: [] }, inbox: { items: [] }, shortcuts: { entities: [], write_ops: [], readonly_ops: [] } },
            interactions: [],
          },
        });
      }
      return wrapToolResult({});
    },
  };

  const ctrl = createM0CardController({ root, doc, bridge });
  // 1. Cold-start empty Virtual Society lands directly on Virtual Society Workbench
  ctrl.applyToolResult(
    wrapToolResult({
      sessions: [],
      active_session_id: null,
      switcher_mode: "directory",
      society: {
        society_id: "default",
        name: "默认虚拟社会",
        individual_hosts: [],
        individuals: [],
        enterprises: [],
        institutions: [],
        bindings: [],
        revocations: [],
        counts: { individuals: 0, individual_hosts: 0, enterprises: 0, institutions: 0, active_bindings: 0 },
      },
    })
  );
  assert.ok(root.querySelector('[data-oo-society-panel="1"]'), "Empty workbench must open Virtual Society panel");
  assert.match(root.textContent, /虚拟社会尚未注册任何世界主体/);

  // 2. Click CTA to load OntologyRegistry & multi-select 2 ontologies
  const ctaBtn = root.querySelector('[data-oo-society-cta="instantiate"]');
  assert.ok(ctaBtn);
  await ctaBtn.dispatch("click");
  const cbs = root.querySelectorAll(".oo-soc-checkbox");
  assert.equal(cbs.length, 2);
  cbs[0].checked = true;
  await cbs[0].dispatch("change");
  const cbs2 = root.querySelectorAll(".oo-soc-checkbox");
  cbs2[1].checked = true;
  await cbs2[1].dispatch("change");
  assert.match(root.textContent, /已选 2 个本体论：标准销售订单履约 \+ 标准库存台账/);

  const nameInp = root.querySelector('[data-oo-inst-display-name="1"]');
  nameInp.value = "星河综合商贸";
  await nameInp.dispatch("input");
  const idInp = root.querySelector('[data-oo-inst-id="1"]');
  idInp.value = "star_corp";
  await idInp.dispatch("input");
  const catSel = root.querySelector('[data-oo-inst-category="1"]');
  catSel.value = "enterprise";
  await catSel.dispatch("change");

  const subBtn = root.querySelector('[data-oo-inst-submit="1"]');
  assert.equal(subBtn.disabled, false);
  await subBtn.dispatch("click");
  const instCall = calls.find((c) => c.name === "world_ops" && c.arguments.op === "instantiate_world");
  assert.ok(instCall);
  assert.deepEqual(instCall.arguments.ontology_ids, ["stdlib:order_to_cash", "stdlib:inventory_ledger"]);
  assert.equal(instCall.arguments.category, "enterprise");
  assert.equal(ctrl.state._societyUi.targetCategory, "", "Manual category must reset after successful instantiation");
  assert.match(root.textContent, /已在虚拟社会中成功实例化「星河综合商贸」/);

  // 3. One-click enter newly instantiated world switches into live Role card with 🌐 虚拟社会 toggle in switcher bar
  const enterBtn = root.querySelector('[data-oo-enter-created="star_corp"]');
  assert.ok(enterBtn);
  await enterBtn.dispatch("click");
  assert.match(root.textContent, /运营岗 · 上岗工作台/);
  assert.ok(root.querySelector('[data-oo-society-toggle="1"]'), "Top bar must expose 🌐 虚拟社会 toggle in directory mode");
  assert.match(root.textContent, /正式库 · 星河综合商贸/);

  // 4. R1 P1/P2 Ratchets: opening 🌐 虚拟社会 hides redundant 返回当前工作台 in card head, and module nav honors entity order
  const socToggle = root.querySelector('[data-oo-society-toggle="1"]');
  await socToggle.dispatch("click");
  assert.equal(
    root.querySelectorAll("button").some((b) => b.textContent.includes("返回当前工作台")),
    false,
    "Should not duplicate 返回当前工作台 when top bar already shows 返回岗位"
  );
  const { groupEntitiesForRoleNav } = await import("../src/formatters.js");
  const nav = groupEntitiesForRoleNav(
    ["OwnE1", "OwnE2", "OwnE3", "OwnE4", "BaseE1", "BaseE2", "BaseE3"],
    { OwnE1: "master", OwnE2: "ledger", OwnE3: "document", OwnE4: "ledger", BaseE1: "master", BaseE2: "master", BaseE3: "ledger" },
    { OwnE1: "own_mod", OwnE2: "own_mod", OwnE3: "own_mod", OwnE4: "own_mod", BaseE1: "base_mod", BaseE2: "base_mod", BaseE3: "base_mod" },
    { base_mod: "基础主数据目录", own_mod: "本岗位专属台账" },
    {}
  );
  assert.equal(nav.grouped, true);
  assert.equal(nav.groups[0].key, "mod:own_mod", "Own-module group must appear BEFORE inherited base_mod");
});

test("RFC-0012: Virtual Society private chat vs enterprise counter chat, self-service portal & staff reception queue", async () => {
  const { doc, root } = createFakeDoc();
  const calls = [];
  let currentMode = "ai";
  let staffReplies = [];
  const bridge = {
    canSendMessage: () => false,
    callServerTool: async (req) => {
      calls.push(req);
      const op = req.arguments && req.arguments.op;
      if (req.name === "world_ops" && op === "counter_open_thread") {
        const isPerson = String(req.arguments.world_uri || "").includes("P-ZHANG");
        return wrapToolResult({
          target_display_name: isPerson ? "张三" : "星海商行",
          thread: {
            thread_id: isPerson ? "ct_person_1" : "ct_bank_1",
            target_world_uri: req.arguments.world_uri || "world://acme/store_01",
            public_role: req.arguments.public_role || "PersonalReceptionRole",
            public_role_label: isPerson ? "个人私聊与洽谈" : "对外接待柜台",
            caller_world_uri: "ext:visitor",
            caller_display_name: "访客",
            handler_mode: isPerson ? "ai" : "human",
            status: "OPEN",
          },
          turns: [],
        });
      }
      if (req.name === "world_ops" && op === "counter_send_message") {
        const isPerson = req.arguments.thread_id === "ct_person_1";
        return wrapToolResult({
          target_display_name: isPerson ? "张三" : "星海商行",
          thread: {
            thread_id: req.arguments.thread_id,
            target_world_uri: isPerson ? "world://std_natural_person/P-ZHANG" : "world://acme/store_01",
            public_role: isPerson ? "PersonalReceptionRole" : "CounterDeskRole",
            public_role_label: isPerson ? "个人私聊与洽谈" : "对外接待柜台",
            handler_mode: isPerson ? "ai" : "human",
            status: isPerson ? "OPEN" : "WAITING_STAFF",
          },
          turns: [
            { turn_id: "t1", seq: 1, sender_side: "caller", sender_display_name: "访客", text: req.arguments.message, receipts: [] },
            {
              turn_id: "t2",
              seq: 2,
              sender_side: isPerson ? "counter" : "system",
              sender_display_name: isPerson ? "个人私聊与洽谈（AI 接待）" : "系统提示",
              text: isPerson ? "你好！我是张三本人，请问有什么事？" : "消息已送达柜台接待队列，请等待工作人员回复。",
              receipts: isPerson ? [] : [{ action: "DemoService.submit", label: "业务登记", summary: "已办结：业务登记", details: { 单号: "ORD-001" } }],
            },
          ],
        });
      }
      if (req.name === "world_ops" && op === "open_society_world") {
        return wrapToolResult({
          session_id: "s_pub_1",
          sessions: [{ session_id: "s_pub_1", ontology: "acme_store", role: "__public__", surface: "public", mode: "live", world_id: "live:store_01", display_name: "公众访客" }],
          card: {
            schema: "oo.card/v1",
            card_type: "role",
            card_id: "card_pub_1",
            ontology: "acme_store",
            session_id: "s_pub_1",
            mode: "live",
            clock_now: "2026-12-29T10:00:00Z",
            actor: { actor_id: "ext:guest", display_name: "公众访客", role: "__public__", rls_tags: {} },
            title: "星海商行 · 公开服务台",
            payload: {
              ontology_label: "星海商行",
              role: {
                name: "公开服务台",
                public: true,
                world_display_name: "星海商行",
                public_roles: [{ name: "CounterDeskRole", label: "对外接待柜台", handler_mode: "human" }],
                sops: [],
              },
              inbox: { items: [] },
              shortcuts: { entities: [], write_ops: [], readonly_ops: [] },
            },
            interactions: [],
          },
        });
      }
      if (req.name === "world_ops" && op === "counter_list_threads") {
        return wrapToolResult({
          managed_public_roles: [{ name: "PersonalReceptionRole", label: "个人私聊与洽谈", handler_mode: currentMode }],
          count: 1,
          threads: [
            {
              thread_id: "ct_person_1",
              public_role: "PersonalReceptionRole",
              public_role_label: "个人私聊与洽谈",
              caller_world_uri: "world://std_natural_person/P-FRIEND",
              caller_display_name: "老同学李四",
              handler_mode: currentMode,
              status: staffReplies.length > 0 ? "OPEN" : "WAITING_STAFF",
              turns: [
                { turn_id: "t1", seq: 1, sender_side: "caller", sender_display_name: "老同学李四", text: "周末聚餐吗？", receipts: [] },
                ...staffReplies,
              ],
            },
          ],
        });
      }
      if (req.name === "world_ops" && op === "counter_set_mode") {
        currentMode = req.arguments.handler_mode;
        return wrapToolResult({ public_role: req.arguments.public_role, handler_mode: currentMode });
      }
      if (req.name === "world_ops" && op === "counter_reply") {
        staffReplies.push({ turn_id: "t2", seq: 2, sender_side: "counter", sender_display_name: "张三", text: req.arguments.message, receipts: [] });
        return wrapToolResult({ thread: { thread_id: req.arguments.thread_id, status: "OPEN" }, turns: staffReplies });
      }
      return wrapToolResult({});
    },
  };

  const ctrl = createM0CardController({ root, doc, bridge });
  ctrl.applyToolResult(
    wrapToolResult({
      sessions: [],
      active_session_id: null,
      switcher_mode: "directory",
      society: {
        society_id: "default",
        name: "默认虚拟社会",
        individual_hosts: [],
        individuals: [
          {
            instance_id: "P-ZHANG",
            world_uri: "world://std_natural_person/P-ZHANG",
            display_name: "张三",
            status: "active",
            profile: { person_id: "P-ZHANG", skill_tier: "skilled" },
            subject_role: "NaturalPersonRole",
            subject_actor_id: "person:P-ZHANG",
            public_roles: [{ name: "PersonalReceptionRole", label: "个人私聊与洽谈" }],
          },
        ],
        enterprises: [
          {
            instance_id: "store_01",
            world_uri: "world://acme_store/store_01",
            display_name: "星海商行",
            category: "enterprise",
            ontology_name: "acme_store",
            roles: [{ name: "ClerkRole", label: "业务员" }],
            public_roles: [{ name: "CounterDeskRole", label: "对外接待柜台" }],
            public_services: ["StorePublicService"],
            unbound_requires: [],
            active_bindings_count: 1,
          },
        ],
        institutions: [],
        bindings: [],
        revocations: [],
        counts: { individuals: 1, individual_hosts: 0, enterprises: 1, institutions: 0, active_bindings: 1 },
      },
    })
  );

  // 1. Virtual Society cards render 💬 发私聊 (person) and 💬 联系柜台 + 🧾 自助服务 (enterprise)
  const chatPersonBtn = root.querySelector('[data-oo-chat-person="P-ZHANG"]');
  const chatCorpBtn = root.querySelector('[data-oo-chat-world="store_01"]');
  const selfSvcBtn = root.querySelector('[data-oo-public-world="store_01"]');
  assert.ok(chatPersonBtn, "Natural person card must expose 💬 发私聊");
  assert.ok(chatCorpBtn, "Enterprise card must expose 💬 联系柜台");
  assert.ok(selfSvcBtn, "Enterprise card with public_services must expose 🧾 自助服务");

  // 2. Open Natural-Person Private Chat & send message -> prominent Context Header + AI badge + reply bubble (zero raw world:// URI in prose)
  await chatPersonBtn.dispatch("click");
  assert.ok(root.querySelector('[data-oo-counter-chat="1"]'));
  assert.match(root.textContent, /当前对话上下文：张三 · 个人私聊与洽谈/);
  assert.match(root.textContent, /🤖 AI 接待/);
  assert.match(root.textContent, /独立私聊上下文：仅限「张三」个人视角/);
  assert.doesNotMatch(root.textContent, /world:\/\//);
  const inp = root.querySelector('[data-oo-counter-input="1"]');
  inp.value = "你好张三，周末有空吗？";
  await inp.dispatch("input");
  await root.querySelector('[data-oo-counter-send="1"]').dispatch("click");
  assert.match(root.textContent, /你好！我是张三本人/);

  // 3. Close private chat -> click 🧾 自助服务 opens surface='public' with portal counter link AND NO 🌐 虚拟社会 escape button (DEF-009)
  await root.querySelector('[data-oo-counter-close="1"]').dispatch("click");
  await root.querySelector('[data-oo-public-world="store_01"]').dispatch("click");
  const openPubCall = calls.find((c) => c.name === "world_ops" && c.arguments.op === "open_society_world");
  assert.equal(openPubCall.arguments.surface, "public");
  assert.ok(root.querySelector('[data-oo-portal-chat="CounterDeskRole"]'), "Public portal card must expose counter chat button");
  assert.equal(root.querySelector('[data-oo-society-toggle="1"]'), null, "Public portal opened from Virtual Society MUST NOT expose 🌐 虚拟社会 escape button (DEF-009)");

  // 4. Internal Role workbench (even in production mode!) shows 💬 接待队列 (1), toggles AI -> Human, and replies
  ctrl.applyToolResult(
    wrapToolResult({
      switcher_mode: "production",
      sessions: [
        {
          session_id: "s_zhang",
          ontology: "std_natural_person",
          role: "NaturalPersonRole",
          role_label: "自然人自主岗",
          surface: "role",
          actor_id: "person:P-ZHANG",
          display_name: "张三",
          mode: "live",
          world_id: "live:citizens",
        },
      ],
      card: {
        schema: "oo.card/v1",
        card_type: "role",
        card_id: "card_zhang_1",
        ontology: "std_natural_person",
        session_id: "s_zhang",
        mode: "live",
        clock_now: "2026-12-29T10:00:00Z",
        actor: { actor_id: "person:P-ZHANG", display_name: "张三", role: "NaturalPersonRole", rls_tags: { person_id: "P-ZHANG" } },
        title: "自然人自主岗 · 上岗工作台",
        payload: {
          ontology_label: "自然人世界",
          role: {
            name: "NaturalPersonRole",
            managed_public_roles: [{ name: "PersonalReceptionRole", label: "个人私聊与洽谈", handler_mode: "ai", waiting_count: 1, open_count: 1 }],
            sops: [],
          },
          inbox: { items: [] },
          shortcuts: { entities: [], write_ops: [], readonly_ops: [] },
        },
        interactions: [],
      },
    })
  );
  const qToggle = root.querySelector('[data-oo-staff-queue-toggle="1"]');
  assert.ok(qToggle, "Managed public role must expose 💬 接待队列 even in production mode");
  assert.match(qToggle.textContent, /接待队列 \(1\)/);
  await qToggle.dispatch("click");
  assert.ok(root.querySelector('[data-oo-staff-queue="1"]'));
  assert.match(root.textContent, /老同学李四/);
  assert.match(root.textContent, /周末聚餐吗/);

  // Toggle AI -> Human
  await root.querySelector('[data-oo-counter-mode-toggle="PersonalReceptionRole"]').dispatch("click");
  assert.equal(currentMode, "human");
  assert.match(root.textContent, /👤 人工接待/);

  // Send staff reply & verify staff perspective puts staff's own bubble on .oo-chat-self (right) and caller on .oo-chat-other (left)
  const rInp = root.querySelector('[data-oo-staff-reply-input="ct_person_1"]');
  rInp.value = "周六晚上老地方见！";
  await rInp.dispatch("input");
  await root.querySelector('[data-oo-staff-reply-send="ct_person_1"]').dispatch("click");
  assert.match(root.textContent, /周六晚上老地方见/);
  const qPanel = root.querySelector('[data-oo-staff-queue="1"]');
  const staffSelfBubbles = qPanel.querySelectorAll(".oo-chat-self");
  const staffOtherBubbles = qPanel.querySelectorAll(".oo-chat-other");
  assert.ok(staffSelfBubbles.some((n) => n.textContent.includes("周六晚上老地方见")));
  assert.ok(staffOtherBubbles.some((n) => n.textContent.includes("周末聚餐吗")));
});

test("M2 Peer-Dispatch R1 ratchets: hide public SOP, auto-refresh role counts after write+back, chat topbar context & XSS-safe chat Markdown", async () => {
  const { doc, root } = createFakeDoc();
  const calls = [];
  let roleCount = 0;
  const bridge = {
    canSendMessage: () => false,
    callServerTool: async (req) => {
      calls.push(req);
      if (req.name === "dry_run_action") {
        return wrapToolResult({
          card: {
            schema: "oo.card/v1",
            card_type: "service",
            card_id: "card_dry_1",
            ontology: "demo_corp",
            session_id: "s_mgr",
            mode: "live",
            clock_now: "2026-12-29T12:00:00Z",
            actor: { actor_id: "human:mgr", display_name: "默认店长", role: "ManagerRole", rls_tags: {} },
            title: "试算",
            payload: { phase: "dry_run_preview", params_hash: "h1", diff_hash: "d1", target: { name: "DemoSvc.add_item" } },
            interactions: [
              {
                id: "commit_add_item",
                label: "确认提交",
                execution: {
                  tool: "invoke_action",
                  params: { session_id: "s_mgr", action: "DemoSvc.add_item", params: {}, expected_params_hash: "h1", expected_diff_hash: "d1" },
                },
              },
            ],
          },
        });
      }
      if (req.name === "invoke_action") {
        roleCount = 2;
        return wrapToolResult({
          card: {
            schema: "oo.card/v1",
            card_type: "service",
            card_id: "card_com_1",
            ontology: "demo_corp",
            session_id: "s_mgr",
            mode: "live",
            clock_now: "2026-12-29T12:00:01Z",
            actor: { actor_id: "human:mgr", display_name: "默认店长", role: "ManagerRole", rls_tags: {} },
            title: "已提交",
            payload: { phase: "committed", target: { name: "DemoSvc.add_item" }, staged_outbox: [] },
            interactions: [
              {
                id: "view_after_Item_I-1",
                label: "查看详情",
                execution: { tool: "query_objects", params: { session_id: "s_mgr", entity: "Item", where: { item_id: "I-1" } } },
              },
            ],
          },
        });
      }
      if (req.name === "query_objects") {
        return wrapToolResult({
          card: {
            schema: "oo.card/v1",
            card_type: "entity",
            card_id: "card_ent_i1",
            ontology: "demo_corp",
            session_id: "s_mgr",
            mode: "live",
            clock_now: "2026-12-29T12:00:02Z",
            actor: { actor_id: "human:mgr", display_name: "默认店长", role: "ManagerRole", rls_tags: {} },
            title: "项目 · I-1",
            payload: { view: "detail", entity_type: "Item", primary_key_field: "item_id", primary_key: "I-1", fields: [] },
            interactions: [],
          },
        });
      }
      if (req.name === "get_role_handbook") {
        return wrapToolResult({
          card: {
            schema: "oo.card/v1",
            card_type: "role",
            card_id: `card_role_refreshed_${roleCount}`,
            ontology: "demo_corp",
            session_id: "s_mgr",
            mode: "live",
            clock_now: "2026-12-29T12:00:03Z",
            actor: { actor_id: "human:mgr", display_name: "默认店长", role: "ManagerRole", rls_tags: {} },
            title: "店长岗位 · 上岗工作台",
            payload: {
              ontology_label: "星海门店",
              role: { name: "ManagerRole", sops: [{ name: "s1", trigger: "内部排班规范", instructions: "仅内部可见" }] },
              inbox: { items: [] },
              shortcuts: {
                entities: ["Item"],
                entity_labels: { Item: "档案台账" },
                entity_counts: { Item: roleCount },
                write_ops: [],
                readonly_ops: [],
              },
            },
            interactions: [],
          },
        });
      }
      if (req.name === "world_ops" && req.arguments.op === "counter_open_thread") {
        return wrapToolResult({
          target_display_name: "张三",
          thread: {
            thread_id: "ct_md_1",
            target_world_uri: "world://std_natural_person/P-ZHANG",
            public_role: "PersonalReceptionRole",
            public_role_label: "个人私聊与洽谈",
            handler_mode: "ai",
            status: "OPEN",
          },
          turns: [
            {
              turn_id: "t1",
              seq: 1,
              sender_side: "counter",
              sender_display_name: "张三（AI 接待）",
              text: "你好！以下是**今日菜单**（注意 <script>alert(1)</script> 绝不执行）：\n| 饮品 | 售价 |\n| --- | --- |\n| **美式** | 18元 |\n| 拿铁 | 24元 |",
              receipts: [],
            },
          ],
        });
      }
      if (req.name === "world_ops" && req.arguments.op === "society_overview") {
        return wrapToolResult({
          society: {
            society_id: "default",
            name: "默认虚拟社会",
            individual_hosts: [],
            individuals: [
              {
                instance_id: "P-ZHANG",
                world_uri: "world://std_natural_person/P-ZHANG",
                display_name: "张三",
                status: "active",
                public_roles: [{ name: "PersonalReceptionRole", label: "个人私聊与洽谈" }],
              },
            ],
            enterprises: [],
            institutions: [],
            bindings: [],
            revocations: [],
            counts: { individuals: 1, individual_hosts: 0, enterprises: 0, institutions: 0, active_bindings: 0 },
          },
        });
      }
      return wrapToolResult({});
    },
  };

  const ctrl = createM0CardController({ root, doc, bridge });

  // 1. P1 #1: surface='public' MUST hide internal SOP banner ('岗位操作指引')
  ctrl.applyToolResult(
    wrapToolResult({
      switcher_mode: "directory",
      sessions: [
        { session_id: "s_pub", ontology: "demo_corp", role: "__public__", role_label: "公开服务台", surface: "public", actor_id: "ext:guest", display_name: "公众访客", mode: "live", world_id: "live" },
      ],
      society: {
        name: "默认虚拟社会",
        individual_hosts: [],
        individuals: [{ instance_id: "P-ZHANG", world_uri: "world://std_natural_person/P-ZHANG", display_name: "张三", status: "active", public_roles: [{ name: "PersonalReceptionRole", label: "个人私聊与洽谈" }] }],
        enterprises: [],
        institutions: [],
        bindings: [],
        revocations: [],
        counts: { individuals: 1, individual_hosts: 0, enterprises: 0, institutions: 0, active_bindings: 0 },
      },
      card: {
        schema: "oo.card/v1",
        card_type: "role",
        card_id: "card_pub_sop",
        ontology: "demo_corp",
        session_id: "s_pub",
        mode: "live",
        clock_now: "2026-12-29T12:00:00Z",
        actor: { actor_id: "ext:guest", display_name: "公众访客", role: "__public__", rls_tags: {} },
        title: "星海门店 · 公开服务台",
        payload: {
          ontology_label: "星海门店",
          role: {
            name: "公开服务台",
            public: true,
            world_display_name: "星海门店",
            public_roles: [{ name: "CounterRole", label: "门店柜台接待", handler_mode: "ai" }],
            sops: [{ name: "internal_sop", trigger: "内部员工接单细则", instructions: "禁止向顾客泄露 internal_method_xyz" }],
          },
          inbox: { items: [] },
          shortcuts: { entities: [], write_ops: [], readonly_ops: [] },
        },
        interactions: [],
      },
    })
  );
  assert.equal(root.querySelector(".oo-sop-banner"), null, "Public self-service page must hide internal SOP banner");
  assert.doesNotMatch(root.textContent, /内部员工接单细则/);

  // 2. P0 (DEF-009): surface='public' MUST NOT expose 🌐 虚拟社会 escape toggle even when caller payload carried society metadata
  assert.equal(root.querySelector('[data-oo-society-toggle="1"]'), null, "Public portal MUST NOT expose 🌐 虚拟社会 escape button (DEF-009)");

  // 2b. P1 #3 & P2 #4: Opening private chat from an internal role's Virtual Society view replaces top bar with real chat target & renders XSS-safe Markdown table + bold
  ctrl.applyToolResult(
    wrapToolResult({
      switcher_mode: "directory",
      sessions: [
        { session_id: "s_mgr", ontology: "demo_corp", role: "ManagerRole", role_label: "店长", surface: "role", actor_id: "human:mgr", display_name: "林经理", mode: "live", world_id: "live" },
      ],
      society: {
        name: "默认虚拟社会",
        individual_hosts: [],
        individuals: [{ instance_id: "P-ZHANG", world_uri: "world://std_natural_person/P-ZHANG", display_name: "张三", status: "active", public_roles: [{ name: "PersonalReceptionRole", label: "个人私聊与洽谈" }] }],
        enterprises: [],
        institutions: [],
        bindings: [],
        revocations: [],
        counts: { individuals: 1, individual_hosts: 0, enterprises: 0, institutions: 0, active_bindings: 0 },
      },
      card: {
        schema: "oo.card/v1",
        card_type: "role",
        card_id: "card_mgr_soc",
        ontology: "demo_corp",
        session_id: "s_mgr",
        mode: "live",
        clock_now: "2026-12-29T12:00:00Z",
        actor: { actor_id: "human:mgr", display_name: "林经理", role: "ManagerRole", rls_tags: {} },
        title: "星海门店 · 店长",
        payload: { role: { name: "ManagerRole", sops: [] }, inbox: { items: [] }, shortcuts: { entities: [], write_ops: [], readonly_ops: [] } },
        interactions: [],
      },
    })
  );
  await root.querySelector('[data-oo-society-toggle="1"]').dispatch("click");
  await root.querySelector('[data-oo-chat-person="P-ZHANG"]').dispatch("click");
  const topbar = root.querySelector('[data-oo-chat-topbar="1"]');
  assert.ok(topbar, "Top bar must switch to dedicated chat context bar");
  assert.match(topbar.textContent, /张三 · 个人私聊/);
  assert.doesNotMatch(topbar.textContent, /公众访客/);
  assert.doesNotMatch(topbar.textContent, /返回岗位/);
  assert.ok(root.querySelector("strong"), "Markdown **bold** must render as <strong>");
  assert.ok(root.querySelector(".oo-chat-table"), "Markdown pipe table must render as HTML table");
  assert.equal(root.querySelector("script"), null, "Raw <script> tag must NEVER be parsed as DOM element");
  assert.match(root.textContent, /<script>alert\(1\)<\/script>/);
  await root.querySelector('[data-oo-chat-topbar-exit="1"]').dispatch("click");

  // 3. P1 #2: Direct write action + view_after detail -> clicking ← 返回 MUST auto-refresh Role workbench counts (0 -> 2)!
  ctrl.applyToolResult(
    wrapToolResult({
      switcher_mode: "directory",
      sessions: [
        { session_id: "s_mgr", ontology: "demo_corp", role: "ManagerRole", role_label: "店长岗位", surface: "role", actor_id: "human:mgr", display_name: "默认店长", mode: "live", world_id: "live" },
      ],
      card: {
        schema: "oo.card/v1",
        card_type: "role",
        card_id: "card_role_0",
        ontology: "demo_corp",
        session_id: "s_mgr",
        mode: "live",
        clock_now: "2026-12-29T12:00:00Z",
        actor: { actor_id: "human:mgr", display_name: "默认店长", role: "ManagerRole", rls_tags: {} },
        title: "店长岗位 · 上岗工作台",
        payload: {
          ontology_label: "星海门店",
          role: { name: "ManagerRole", sops: [{ name: "s1", trigger: "内部排班规范", instructions: "仅内部可见" }] },
          inbox: { items: [] },
          shortcuts: {
            entities: ["Item"],
            entity_labels: { Item: "档案台账" },
            entity_counts: { Item: 0 },
            write_ops: [{ name: "DemoSvc.add_item", kind: "service_op", description: "登记新记录", requires_confirm: false, input_schema: { type: "object", properties: {} } }],
            readonly_ops: [],
          },
        },
        interactions: [],
      },
    })
  );
  assert.ok(root.querySelector(".oo-sop-banner"), "Internal Role workbench must still show SOP banner");
  assert.match(root.textContent, /档案台账（0）/);
  const addBtn = root.querySelectorAll("button").find((b) => b.textContent.includes("登记新记录"));
  assert.ok(addBtn);
  await addBtn.dispatch("click");
  await new Promise((r) => setTimeout(r, 0));
  // Now on entity detail card I-1; click ← 返回
  const backBtn = root.querySelectorAll("button").find((b) => b.textContent === "← 返回");
  assert.ok(backBtn);
  await backBtn.dispatch("click");
  await new Promise((r) => setTimeout(r, 0));
  assert.ok(calls.some((c) => c.name === "get_role_handbook"), "Returning to Role home after write must call get_role_handbook");
  assert.match(root.textContent, /档案台账（2）/);
});

test("Situation-First Workbench: compact single topbar, ? SOP drawer, Entity.kind sidebar, Onboarding->KPI, Action-in-Row & semantic styles", async () => {
  const { doc, root } = createFakeDoc();
  const calls = [];
  const bridge = {
    canSendMessage: () => false,
    callServerTool: async (req) => {
      calls.push(req);
      if (req.name === "query_objects" && req.arguments.entity === "MasterCatalog") {
        return wrapToolResult({
          card: {
            schema: "oo.card/v1",
            card_type: "entity",
            card_id: "card_cat_tbl",
            ontology: "sit_demo",
            session_id: "s_ops",
            mode: "live",
            clock_now: "2026-12-30T08:00:00Z",
            actor: { actor_id: "human:lead", display_name: "林主管", role: "OpsLead", rls_tags: {} },
            title: "基础目录列表",
            payload: {
              view: "table",
              entity_type: "MasterCatalog",
              entity_label: "基础目录",
              primary_key_field: "catalog_id",
              columns: [
                { name: "catalog_id", label: "目录编号" },
                { name: "title", label: "目录名称" },
              ],
              rows: [{ catalog_id: "CAT-01", title: "标准工位" }],
              total: 1,
              create_actions: [
                { action: "OpsSvc.add_catalog", label: "新增目录项", style: "primary", requires_confirm: false, has_extra_required: true },
              ],
              row_actions: {
                "CAT-01": [
                  {
                    action: "MasterCatalog.deactivate_catalog",
                    label: "停用目录项",
                    style: "danger",
                    requires_confirm: true,
                    prefill: { catalog_id: "CAT-01" },
                    has_extra_required: false,
                  },
                ],
              },
            },
            interactions: [],
          },
        });
      }
      return wrapToolResult({ ok: true });
    },
  };

  const ctrl = createM0CardController({ root, doc, bridge });

  // 1. Empty-world cold start: Onboarding Guide Card shown, KPI strip absent, SOP hidden behind ? 岗位指引 drawer, no redundant legacy Role header
  ctrl.applyToolResult(
    wrapToolResult({
      switcher_mode: "directory",
      sessions: [
        {
          session_id: "s_ops",
          ontology: "sit_demo",
          ontology_label: "通用演示世界",
          role: "OpsLead",
          role_label: "日常主管",
          surface: "role",
          actor_id: "human:lead",
          display_name: "林主管",
          mode: "live",
          world_id: "live",
        },
      ],
      card: {
        schema: "oo.card/v1",
        card_type: "role",
        card_id: "card_sit_empty",
        ontology: "sit_demo",
        session_id: "s_ops",
        mode: "live",
        clock_now: "2026-12-30T08:00:00Z",
        actor: { actor_id: "human:lead", display_name: "林主管", role: "OpsLead", rls_tags: {} },
        title: "日常主管 · 上岗工作台",
        payload: {
          ontology_label: "通用演示世界",
          role: {
            name: "OpsLead",
            managed_public_roles: [{ name: "FrontDesk", label: "对外接待", waiting_count: 1 }],
            sops: [{ name: "daily_rule", trigger: "日常办理规程", instructions: "请先初始化经营台账再处理单据。" }],
          },
          inbox: { items: [] },
          shortcuts: { entities: [], write_ops: [], readonly_ops: [] },
          dashboard: {
            world_display_name: "通用演示世界",
            nav_groups: [
              { key: "document", label: "日常业务", icon: "📄", items: [{ entity: "LiveRecord", label: "日常单据", count: 0, active_count: 0 }] },
              { key: "ledger", label: "经营台账", icon: "📒", items: [{ entity: "CoreLedger", label: "核心台账", count: 0, active_count: 0 }] },
              { key: "master", label: "基础配置", icon: "🗂", items: [{ entity: "MasterCatalog", label: "基础目录", count: 0, active_count: 0 }] },
            ],
            has_inbox_nav: true,
            inbox_count: 0,
            kpi_strip: [],
            onboarding: {
              title: "首次启用 · 通用演示世界",
              subtitle: "先完成初始化建档",
              actions: [{ name: "OpsSvc.init_ledger", label: "初始化台账", style: "primary", requires_confirm: false, has_extra_required: true }],
            },
            active_queues: [],
            total_live_docs: 0,
            primary_actions: [{ name: "OpsSvc.init_ledger", label: "初始化台账", style: "primary", requires_confirm: false, has_extra_required: true }],
            other_write_actions: [],
            secondary_readonly: [],
          },
        },
        interactions: [],
      },
    })
  );

  assert.ok(root.querySelector('[data-oo-wb-layout="1"]'), "expected Situation-First 2-column layout");
  assert.ok(root.querySelector('[data-oo-wb-sidebar="1"]'), "expected left Entity.kind sidebar");
  assert.ok(root.querySelector('[data-oo-wb-onboarding="1"]'), "expected empty-world Onboarding Guide Card");
  assert.equal(root.querySelector('[data-oo-wb-kpi-strip="1"]'), null, "KPI strip should be hidden when onboarding is active");
  assert.equal(root.querySelector(".oo-sop-banner"), null, "hero SOP banner must stay off main screen in Situation-First mode");
  assert.equal(root.querySelector('[data-oo-sop-drawer="1"]'), null, "SOP drawer must be collapsed by default");
  assert.match(root.querySelector(".oo-switcher-current").textContent, /通用演示世界 · 林主管 · 日常主管/);

  // Toggle ? 岗位指引 drawer in top bar
  await root.querySelector('[data-oo-sop-toggle="1"]').dispatch("click");
  assert.ok(root.querySelector('[data-oo-sop-drawer="1"]'), "clicking ? 岗位指引 must open SOP drawer");
  assert.match(root.querySelector('[data-oo-sop-drawer="1"]').textContent, /日常办理规程/);
  await root.querySelector('[data-oo-sop-drawer-close="1"]').dispatch("click");
  assert.equal(root.querySelector('[data-oo-sop-drawer="1"]'), null);

  // 2. Populated world: Onboarding disappears, KPI strip renders, active queue Action-in-Row works (confirm vs prefilled form) & semantic button colors respected
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "role",
        card_id: "card_sit_live",
        ontology: "sit_demo",
        session_id: "s_ops",
        mode: "live",
        clock_now: "2026-12-30T08:05:00Z",
        actor: { actor_id: "human:lead", display_name: "林主管", role: "OpsLead", rls_tags: {} },
        title: "日常主管 · 上岗工作台",
        payload: {
          ontology_label: "通用演示世界",
          role: {
            name: "OpsLead",
            managed_public_roles: [{ name: "FrontDesk", label: "对外接待", waiting_count: 1 }],
            sops: [{ name: "daily_rule", trigger: "日常办理规程", instructions: "请先初始化经营台账再处理单据。" }],
          },
          inbox: { items: [] },
          shortcuts: { entities: [], write_ops: [], readonly_ops: [] },
          dashboard: {
            world_display_name: "通用演示世界",
            nav_groups: [
              { key: "document", label: "日常业务", icon: "📄", items: [{ entity: "LiveRecord", label: "日常单据", count: 2, active_count: 2 }] },
              { key: "ledger", label: "经营台账", icon: "📒", items: [{ entity: "CoreLedger", label: "核心台账", count: 1, active_count: 0 }] },
              { key: "master", label: "基础配置", icon: "🗂", items: [{ entity: "MasterCatalog", label: "基础目录", count: 1, active_count: 0 }] },
            ],
            has_inbox_nav: true,
            inbox_count: 0,
            kpi_strip: [
              { label: "可用资金余额", value: "12500.50", formatted_value: "¥12,500.50", kind: "money", entity: "CoreLedger", entity_label: "核心台账", where: { ledger_id: "LED-01" } },
              { label: "活态待处理", value: "2", formatted_value: "2 笔", kind: "active_count", entity: "LiveRecord", entity_label: "日常单据", where: {} },
            ],
            onboarding: null,
            active_queues: [
              {
                entity: "LiveRecord",
                entity_label: "日常单据",
                primary_key_field: "record_id",
                status_field: "status",
                state_labels: { queued: "待受理", processing: "处理中" },
                columns: [
                  { name: "record_id", label: "单据编号" },
                  { name: "status", label: "状态" },
                ],
                ref_labels: {},
                rows: [
                  { record_id: "REC-1", status: "queued" },
                  { record_id: "REC-2", status: "processing" },
                ],
                row_actions: {
                  "REC-1": [
                    {
                      action: "OpsSvc.start_processing",
                      label: "开始受理",
                      style: "primary",
                      requires_confirm: true,
                      prefill: { record_id: "REC-1" },
                      has_extra_required: false,
                    },
                    {
                      action: "LiveRecord.cancel_record",
                      label: "取消单据",
                      style: "danger",
                      requires_confirm: true,
                      prefill: { record_id: "REC-1" },
                      has_extra_required: true,
                    },
                  ],
                  "REC-2": [
                    {
                      action: "OpsSvc.complete_record",
                      label: "验收完结",
                      style: "primary",
                      requires_confirm: false,
                      prefill: { record_id: "REC-2" },
                      has_extra_required: true,
                    },
                  ],
                },
                total_live: 2,
                has_actionable: true,
              },
            ],
            total_live_docs: 2,
            primary_actions: [{ name: "OpsSvc.create_record", label: "新建单据", style: "primary", requires_confirm: false, has_extra_required: true }],
            other_write_actions: [],
            secondary_readonly: [{ service: "OpsSvc", operation: "ledger_summary", display_label: "查询台账汇总", input_schema: { type: "object", properties: {} } }],
          },
        },
        interactions: [],
      },
    })
  );

  assert.equal(root.querySelector('[data-oo-wb-onboarding="1"]'), null);
  const kpiStrip = root.querySelector('[data-oo-wb-kpi-strip="1"]');
  assert.ok(kpiStrip, "expected KPI strip when ledger is populated");
  assert.match(kpiStrip.textContent, /¥12,500\.50/);

  // Semantic button colors: start_processing (requires_confirm=true, style=primary) MUST be oo-btn-primary, cancel_record MUST be oo-btn-danger
  const startBtn = root.querySelector('[data-oo-row-action="OpsSvc.start_processing"]');
  const cancelBtn = root.querySelector('[data-oo-row-action="LiveRecord.cancel_record"]');
  assert.ok(startBtn && startBtn.className.includes("oo-btn-primary") && !startBtn.className.includes("oo-btn-danger"));
  assert.ok(cancelBtn && cancelBtn.className.includes("oo-btn-danger"));

  // Click start_processing (no extra required, requires_confirm=true) -> dry_run_action with form_only: false & prefilled PK
  await startBtn.dispatch("click");
  const lastCall1 = calls[calls.length - 1];
  assert.equal(lastCall1.name, "dry_run_action");
  assert.equal(lastCall1.arguments.action, "OpsSvc.start_processing");
  assert.equal(lastCall1.arguments.form_only, false);
  assert.deepEqual(lastCall1.arguments.params, { record_id: "REC-1" });

  // Click complete_record (has_extra_required=true) -> dry_run_action with form_only: true & prefilled PK
  await root.querySelector('[data-oo-row-action="OpsSvc.complete_record"]').dispatch("click");
  const lastCall2 = calls[calls.length - 1];
  assert.equal(lastCall2.name, "dry_run_action");
  assert.equal(lastCall2.arguments.action, "OpsSvc.complete_record");
  assert.equal(lastCall2.arguments.form_only, true);
  assert.deepEqual(lastCall2.arguments.params, { record_id: "REC-2" });

  // Click sidebar MasterCatalog -> entity table keeps left sidebar + top reception queue + renders [+ 新增目录项] & row danger button
  await root.querySelector('[data-oo-wb-nav-entity="MasterCatalog"]').dispatch("click");
  assert.ok(root.querySelector('[data-oo-wb-sidebar="1"]'), "left sidebar must persist across entity table drill-down");
  assert.ok(root.querySelector('[data-oo-staff-queue-toggle="1"]'), "staff reception queue button must stay visible on entity table views");
  const tblCreate = root.querySelector('[data-oo-table-create="OpsSvc.add_catalog"]');
  assert.ok(tblCreate && tblCreate.className.includes("oo-btn-primary"), "entity table must show [+ 新增...] creation button");
  const tblRowDanger = root.querySelector('[data-oo-row-action="MasterCatalog.deactivate_catalog"]');
  assert.ok(tblRowDanger && tblRowDanger.className.includes("oo-btn-danger"), "entity table must render inline Action-in-Row");

  // Round-1 ratchets:
  // (a) Non-destructive Service form with requires_confirm=true & target.style='primary' MUST render calm blue oo-btn-primary (NOT red oo-btn-danger)
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "service",
        card_id: "card_form_calm_confirm",
        ontology: "sit_demo",
        session_id: "s_ops",
        mode: "live",
        clock_now: "2026-12-30T08:10:00Z",
        actor: { actor_id: "human:lead", display_name: "林主管", role: "OpsLead", rls_tags: {} },
        title: "填写表单 · 发起常规协作",
        payload: {
          phase: "form",
          requires_confirm: true,
          target: { name: "OpsSvc.start_processing", readonly: false, description: "开始受理", style: "primary" },
          input_schema: { type: "object", properties: { record_id: { type: "string", description: "单号" } }, required: ["record_id"] },
          params: { record_id: "REC-1" },
        },
        interactions: [],
      },
    })
  );
  const calmSubmit = root.querySelector("form").querySelectorAll("button").find((b) => b.type === "submit");
  assert.ok(calmSubmit && calmSubmit.className.includes("oo-btn-primary") && !calmSubmit.className.includes("oo-btn-danger"));
  assert.match(calmSubmit.textContent, /✓ 预演并确认/);

  // (b) Cold F5 reload restoring entity table via get_workbench_focus with role_dashboard_meta MUST retain left sidebar & deduplicate identical world/actor name
  const { doc: doc2, root: root2 } = createFakeDoc();
  const ctrl2 = createM0CardController({ root: root2, doc: doc2, bridge });
  ctrl2.applyToolResult(
    wrapToolResult({
      switcher_mode: "directory",
      sessions: [
        {
          session_id: "s_person",
          ontology: "std_natural_person",
          ontology_label: "王小明",
          role: "PersonalOwnerRole",
          role_label: "自然人自主岗",
          surface: "role",
          actor_id: "person:p1",
          display_name: "王小明",
          mode: "live",
          world_id: "live",
        },
      ],
      role_dashboard_meta: {
        dashboard: {
          world_display_name: "王小明",
          nav_groups: [{ key: "ledger", label: "经营台账", icon: "📒", items: [{ entity: "Balance", label: "个人资产负债表", count: 1, active_count: 0 }] }],
          has_inbox_nav: false,
          inbox_count: 0,
          total_live_docs: 0,
        },
        sops: [{ name: "s1", trigger: "个人资产指引", instructions: "安全管理个人资产。" }],
        managed_public_roles: [],
      },
      card: {
        schema: "oo.card/v1",
        card_type: "entity",
        card_id: "card_reload_ent",
        ontology: "std_natural_person",
        session_id: "s_person",
        mode: "live",
        clock_now: "2026-12-30T08:11:00Z",
        actor: { actor_id: "person:p1", display_name: "王小明", role: "PersonalOwnerRole", rls_tags: {} },
        title: "个人资产负债表 列表",
        payload: { view: "table", entity_type: "Balance", primary_key_field: "id", columns: [{ name: "id", label: "编号" }], rows: [], total: 0 },
        interactions: [],
      },
    })
  );
  assert.ok(root2.querySelector('[data-oo-wb-sidebar="1"]'), "F5 reload with role_dashboard_meta must retain left sidebar");
  assert.ok(root2.querySelector('[data-oo-sop-toggle="1"]'), "F5 reload must retain ? 岗位指引 button");
  const curNameText = root2.querySelector(".oo-switcher-current").textContent;
  assert.doesNotMatch(curNameText, /王小明 · 王小明/, "Top bar must not duplicate world name when display_name matches it");

  // (c) oo-team facility ratchets: WorkItem.REJECTED -> 已退回, FSM negative terminal has no trailing '→' & no green oo-fsm-next,
  //     Mailbox CANCELLED badge is neutral, and write commit returning role_dashboard_meta updates left sidebar counts live!
  let committedOnce = false;
  const liveBridge = {
    canSendMessage: () => false,
    callServerTool: async (req) => {
      if (req.name === "dry_run_action") {
        return wrapToolResult({
          card: {
            schema: "oo.card/v1",
            card_type: "service",
            card_id: "card_live_dry",
            ontology: "sit_demo",
            session_id: "s_live",
            mode: "live",
            clock_now: "2026-12-30T08:15:00Z",
            actor: { actor_id: "human:c", display_name: "调度员", role: "Coord", rls_tags: {} },
            title: "试算",
            payload: { phase: "dry_run_preview", params_hash: "ph1", diff_hash: "dh1", target: { name: "register_unit" } },
            interactions: [
              {
                id: "commit_register_unit",
                label: "确认提交",
                execution: {
                  tool: "invoke_action",
                  params: { session_id: "s_live", action: "register_unit", params: {}, expected_params_hash: "ph1", expected_diff_hash: "dh1" },
                },
              },
            ],
          },
        });
      }
      if (req.name === "invoke_action") {
        committedOnce = true;
        return wrapToolResult({
          role_dashboard_meta: {
            dashboard: {
              world_display_name: "演示园区",
              nav_groups: [{ key: "master", label: "基础配置", icon: "🗂", items: [{ entity: "Unit", label: "单元档案", count: 1, active_count: 0 }] }],
              has_inbox_nav: false,
              inbox_count: 0,
              total_live_docs: 0,
            },
            sops: [],
            managed_public_roles: [],
          },
          card: {
            schema: "oo.card/v1",
            card_type: "service",
            card_id: "card_live_com",
            ontology: "sit_demo",
            session_id: "s_live",
            mode: "live",
            clock_now: "2026-12-30T08:15:01Z",
            actor: { actor_id: "human:c", display_name: "调度员", role: "Coord", rls_tags: {} },
            title: "执行成功",
            payload: { phase: "committed", target: { name: "register_unit" }, staged_outbox: [] },
            interactions: [],
          },
        });
      }
      return wrapToolResult({ ok: true });
    },
  };
  const { doc: doc3, root: root3 } = createFakeDoc();
  const ctrl3 = createM0CardController({ root: root3, doc: doc3, bridge: liveBridge });
  ctrl3.applyToolResult(
    wrapToolResult({
      switcher_mode: "directory",
      sessions: [{ session_id: "s_live", ontology: "sit_demo", role: "Coord", role_label: "调度员", surface: "role", actor_id: "human:c", display_name: "调度员", mode: "live", world_id: "live" }],
      role_dashboard_meta: {
        dashboard: {
          world_display_name: "演示园区",
          nav_groups: [{ key: "master", label: "基础配置", icon: "🗂", items: [{ entity: "Unit", label: "单元档案", count: 0, active_count: 0 }] }],
          has_inbox_nav: false,
          inbox_count: 0,
          total_live_docs: 0,
        },
        sops: [],
        managed_public_roles: [],
      },
      card: {
        schema: "oo.card/v1",
        card_type: "entity",
        card_id: "card_fsm_detail",
        ontology: "sit_demo",
        session_id: "s_live",
        mode: "live",
        clock_now: "2026-12-30T08:14:00Z",
        actor: { actor_id: "human:c", display_name: "调度员", role: "Coord", rls_tags: {} },
        title: "工单 · T-1",
        payload: {
          view: "detail",
          entity_type: "Ticket",
          primary_key_field: "ticket_id",
          primary_key: "T-1",
          fsm: {
            current: "open",
            legal_next: ["dispatched", "cancelled"],
            transitions: { open: ["dispatched", "cancelled"], dispatched: ["closed"], closed: [], cancelled: [] },
          },
          state_labels: { open: "待处理", dispatched: "已派单", closed: "已关单", cancelled: "已取消" },
          fields: [{ name: "ticket_id", label: "单号", value: "T-1" }],
          available_actions: [{ action: "register_unit", description: "登记单元", style: "primary", requires_confirm: false, prefill: {}, input_schema: { type: "object", properties: {} } }],
        },
        interactions: [],
      },
    })
  );
  const fsmBadges = root3.querySelectorAll(".oo-fsm-st");
  const cancelBadge = fsmBadges.find((b) => b.textContent.includes("已取消"));
  assert.ok(cancelBadge, "expected cancelled badge in FSM rail");
  assert.equal(cancelBadge.textContent, "已取消", "cancelled terminal state must NOT show trailing ' →'");
  assert.ok(!cancelBadge.className.includes("oo-fsm-next"), "negative terminal state must NOT highlight green oo-fsm-next");
  assert.match(root3.querySelector('[data-oo-wb-nav-entity="Unit"]').textContent, /0/);
  // Trigger write commit -> left sidebar badge MUST immediately jump 0 -> 1 without leaving sub-page!
  const actBtn = root3.querySelectorAll("button").find((b) => b.textContent.includes("登记单元"));
  await actBtn.dispatch("click");
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(committedOnce, true);
  assert.match(root3.querySelector('[data-oo-wb-nav-entity="Unit"]').textContent, /1/);

  // Mailbox history: REJECTED -> 已退回 & CANCELLED -> neutral badge (not green oo-badge-ok)
  ctrl3.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "mailbox",
        card_id: "card_mb_hist",
        ontology: "sit_demo",
        session_id: "s_mb",
        mode: "live",
        clock_now: "2026-12-30T08:16:00Z",
        actor: { actor_id: "organ:w", display_name: "王师傅", role: "FieldOrgan", rls_tags: {} },
        title: "外勤任务收件箱",
        payload: {
          target: { name: "FieldOrgan", display_name: "外勤终端" },
          active: { items: [] },
          history: {
            items: [
              { item_id: "WI-1", status: "REJECTED", summary: "退回任务", resolution: "缺件" },
              { item_id: "WI-2", status: "CANCELLED", summary: "业主撤销", resolution: "已撤销" },
            ],
          },
        },
        interactions: [],
      },
    })
  );
  const histTab = root3.querySelectorAll("button").find((b) => b.textContent.includes("我的已办"));
  await histTab.dispatch("click");
  assert.match(root3.textContent, /已退回/, "WorkItem REJECTED must render uniformly as 已退回");
  assert.doesNotMatch(root3.textContent, /已驳回/, "WorkItem REJECTED must not split into 已驳回");
  const cancelPill = root3.querySelectorAll(".oo-badge").find((b) => b.textContent === "已取消");
  assert.ok(cancelPill && !cancelPill.className.includes("oo-badge-ok"), "CANCELLED history badge must not be green oo-badge-ok");
  assert.match(root3.textContent, /取消原因：已撤销/, "CANCELLED history item should label resolution as 取消原因");
});

test("Scenario 3 M2 UI ratchets: SANDBOX_INTERCEPTED amber pill, sandbox preview banner, sidebar breadcrumb reset, inline Ref jump & reply badge", async () => {
  const toolCalls = [];
  const bridge = {
    canSendMessage: () => false,
    callServerTool: async (req) => {
      toolCalls.push(req);
      if (req.name === "query_objects" && req.arguments?.entity === "HubMaster") {
        return wrapToolResult({
          card: {
            schema: "oo.card/v1",
            card_type: "entity",
            card_id: "card_hub_tbl",
            ontology: "anon_doc",
            session_id: "s_s3",
            mode: "live",
            clock_now: "2026-12-30T08:20:00Z",
            actor: { actor_id: "human:op", display_name: "林专员", role: "OperatorRole", rls_tags: {} },
            title: "站点档案 列表（2 条）",
            payload: {
              view: "table",
              entity_type: "HubMaster",
              entity_label: "站点档案",
              primary_key_field: "hub_id",
              columns: [{ name: "hub_id", label: "站点编号" }],
              rows: [{ hub_id: "HB-1" }],
              role_labels: { OperatorRole: "单据专员" },
            },
            interactions: [],
          },
        });
      }
      if (req.name === "query_objects" && req.arguments?.entity === "OrderDoc") {
        return wrapToolResult({
          card: {
            schema: "oo.card/v1",
            card_type: "entity",
            card_id: "card_doc_det",
            ontology: "anon_doc",
            session_id: "s_s3",
            mode: "live",
            clock_now: "2026-12-30T08:21:00Z",
            actor: { actor_id: "human:op", display_name: "林专员", role: "OperatorRole", rls_tags: {} },
            title: "业务单据主表 · DOC-1",
            payload: {
              view: "detail",
              entity_type: "OrderDoc",
              entity_label: "业务单据主表",
              primary_key_field: "doc_id",
              primary_key: "DOC-1",
              fields: [{ name: "doc_id", label: "单据编号", value: "DOC-1" }],
            },
            interactions: [],
          },
        });
      }
      return wrapToolResult({ ok: true });
    },
  };

  const { doc, root } = createFakeDoc();
  const ctrl = createM0CardController({ root, doc, bridge });

  // 1. P1-1: Sandbox dry_run_preview with staged_outbox MUST warn non-external-write; committed SANDBOX_INTERCEPTED MUST render amber 沙盘已熔断 (NEVER green 已同步完成)
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "service",
        card_id: "card_sb_prev",
        ontology: "anon_doc",
        session_id: "s_sb",
        mode: "sandbox",
        clock_now: "2026-12-30T08:18:00Z",
        actor: { actor_id: "human:op", display_name: "陈主管", role: "OperatorRole", rls_tags: {} },
        title: "变更预演 · 外发至外部台账",
        payload: {
          phase: "dry_run_preview",
          target: { name: "DocOpsService.push_to_ext" },
          staged_outbox: [{ service_label: "外部台账接口", operation_label: "创建外发单", call_id: "c1", params: { doc_id: "DOC-1" } }],
        },
        interactions: [{ id: "confirm_push", label: "确认提交执行", style: "primary", execution: { tool: "invoke_action", params: {} } }],
      },
    })
  );
  assert.match(root.textContent, /沙盘演练模式：确认提交后不会向真实外部系统写入/);
  assert.doesNotMatch(root.textContent, /已同步完成/);

  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "service",
        card_id: "card_sb_com",
        ontology: "anon_doc",
        session_id: "s_sb",
        mode: "sandbox",
        clock_now: "2026-12-30T08:19:00Z",
        actor: { actor_id: "human:op", display_name: "陈主管", role: "OperatorRole", rls_tags: {} },
        title: "执行成功 · 外发至外部台账",
        payload: {
          phase: "committed",
          target: { name: "DocOpsService.push_to_ext" },
          staged_outbox: [
            {
              service_label: "外部台账接口",
              operation_label: "创建外发单",
              call_id: "c1",
              outbox_status: "SANDBOX_INTERCEPTED",
              outbox_result: { sandbox_intercepted: true, message: "blocked" },
              params: { doc_id: "DOC-1" },
            },
          ],
        },
        interactions: [],
      },
    })
  );
  const pills = root.querySelectorAll(".oo-pill");
  assert.ok(pills.some((p) => p.textContent === "沙盘已熔断" && p.className.includes("oo-pill-warn")), "SANDBOX_INTERCEPTED must show amber 沙盘已熔断 pill");
  assert.doesNotMatch(root.textContent, /已同步完成/, "Sandbox intercepted outbox card must NEVER show green 已同步完成");

  // 2. P1-4: Sidebar 📥 协作待办 shows unread reply count and decrements when ✓ 已知悉 is clicked
  // 3. P1-3: Clicking sidebar entity from a deep form card resets breadcrumbs cleanly to RoleHome › TargetEntityTable
  ctrl.applyToolResult(
    wrapToolResult({
      switcher_mode: "directory",
      sessions: [{ session_id: "s_s3", ontology: "anon_doc", role: "OperatorRole", role_label: "单据专员", surface: "role", actor_id: "human:op", display_name: "林专员", mode: "live", world_id: "live" }],
      card: {
        schema: "oo.card/v1",
        card_type: "role",
        card_id: "card_role_s3",
        ontology: "anon_doc",
        session_id: "s_s3",
        mode: "live",
        clock_now: "2026-12-30T08:19:30Z",
        actor: { actor_id: "human:op", display_name: "林专员", role: "OperatorRole", rls_tags: {} },
        title: "单据专员",
        payload: {
          role: { name: "OperatorRole", display_name: "单据专员", sops: [] },
          inbox: { items: [], open_count: 0, in_progress_count: 0 },
          replies: [{ item_id: "WI-REP-1", status: "COMPLETED", summary: "复核完成", resolution: "同意放行", to_target: "ReviewerOrgan" }],
          dashboard: {
            world_display_name: "协同演示",
            nav_groups: [{ key: "master", label: "基础配置", icon: "🗂", items: [{ entity: "HubMaster", label: "站点档案", count: 2, active_count: 0 }] }],
            has_inbox_nav: true,
            inbox_count: 1,
            pending_work_items_count: 0,
            reply_count: 1,
            total_live_docs: 0,
            active_queues: [],
            primary_actions: [],
            other_write_actions: [],
            secondary_readonly: [],
          },
        },
        interactions: [],
      },
    })
  );
  const ibNav = root.querySelector('[data-oo-wb-nav="inbox"]');
  assert.ok(ibNav && ibNav.textContent.includes("1"), "Sidebar 协作待办 must light up numeric badge for unread reply");
  const ackBtn = root.querySelectorAll("button").find((b) => b.textContent.includes("已知悉"));
  assert.ok(ackBtn);
  await ackBtn.dispatch("click");
  assert.doesNotMatch(root.querySelector('[data-oo-wb-nav="inbox"]').textContent, /1/, "Dismissing reply must decrement sidebar inbox badge");

  // Push a form card onto history, then click sidebar entity -> stale form MUST NOT remain in breadcrumbs!
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "service",
        card_id: "card_form_s3",
        ontology: "anon_doc",
        session_id: "s_s3",
        mode: "live",
        clock_now: "2026-12-30T08:19:40Z",
        actor: { actor_id: "human:op", display_name: "林专员", role: "OperatorRole", rls_tags: {} },
        title: "填写表单 · 更新联系人",
        payload: { phase: "form", target: { name: "PartnerMaster.update_contact" }, input_schema: { type: "object", properties: {} }, params: {} },
        interactions: [],
      },
    })
  );
  const hubBtn = root.querySelector('[data-oo-wb-nav-entity="HubMaster"]');
  await hubBtn.dispatch("click");
  await new Promise((r) => setTimeout(r, 0));
  const bcText = root.querySelector(".oo-breadcrumbs").textContent;
  assert.doesNotMatch(bcText, /填写表单/, `Sidebar entity click must reset stale form breadcrumb, got: ${bcText}`);
  assert.match(bcText, /单据专员/, `Breadcrumb root must retain role title, got: ${bcText}`);
  assert.match(bcText, /站点档案/, `Breadcrumb tail must be target entity table, got: ${bcText}`);

  // 4. P1-2B: Inline Ref badge (.oo-ref-link) AND bottom follow button BOTH navigate via query_objects
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "entity",
        card_id: "card_line_det",
        ontology: "anon_doc",
        session_id: "s_s3",
        mode: "live",
        clock_now: "2026-12-30T08:20:30Z",
        actor: { actor_id: "human:op", display_name: "林专员", role: "OperatorRole", rls_tags: {} },
        title: "单据明细行 · LN-1",
        payload: {
          view: "detail",
          entity_type: "OrderDocLine",
          primary_key_field: "line_id",
          primary_key: "LN-1",
          fields: [
            { name: "line_id", label: "明细编号", value: "LN-1" },
            { name: "doc_id", label: "单据编号", value: "DOC-1", ref_target: "OrderDoc", ref_target_label: "业务单据主表" },
          ],
        },
        interactions: [
          {
            id: "follow_doc_id_DOC-1",
            label: "查看关联 业务单据主表 (DOC-1)",
            style: "secondary",
            execution: { tool: "query_objects", params: { session_id: "s_s3", entity: "OrderDoc", where: { doc_id: "DOC-1" }, limit: 1 } },
          },
        ],
      },
    })
  );
  const inlineRefBtn = root.querySelector(".oo-ref-link");
  assert.ok(inlineRefBtn, "Ref field should render clickable .oo-ref-link badge");
  await inlineRefBtn.dispatch("click");
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(root.querySelector(".oo-title").textContent, "业务单据主表 · DOC-1");
});

test("Scenario 4 M2 UI ratchets: P0 public/mailbox topbar isolation, P1-1 all-default form guard, P1-2 readonly retry clears prior results", async () => {
  const calls = [];
  const bridge = {
    canSendMessage: () => false,
    callServerTool: async (req) => {
      calls.push(req);
      if (req.name === "call_readonly_service" && req.arguments?.params?.verify_code === "0000") {
        return {
          isError: true,
          structuredContent: { ok: false, error: "AUTH_FAILED", message: "验证码不匹配，拒绝查询" },
          content: [{ type: "text", text: "验证码不匹配，拒绝查询" }],
        };
      }
      return wrapToolResult({ ok: true });
    },
  };
  const { doc, root } = createFakeDoc();
  const ctrl = createM0CardController({ root, doc, bridge });

  // 1. P0: Standalone public portal with internal sessions present MUST NOT expose 切换身份 ▾, 🌐 虚拟社会, or 正式库!
  ctrl.applyToolResult(
    wrapToolResult({
      switcher_mode: "directory",
      sessions: [
        { session_id: "s_staff", ontology: "sd_demo", role: "StewardRole", role_label: "销售专员", surface: "role", actor_id: "human:lin", display_name: "林晓梅", mode: "live", world_id: "live" },
        { session_id: "s_pub", ontology: "sd_demo", role: "__public__", role_label: "公开服务台", surface: "public", actor_id: "guest:pub", display_name: "公众访客", mode: "live", world_id: "live" },
      ],
      card: {
        schema: "oo.card/v1",
        card_type: "role",
        card_id: "card_pub_iso",
        ontology: "sd_demo",
        session_id: "s_pub",
        mode: "live",
        clock_now: "2026-12-30T08:30:00Z",
        actor: { actor_id: "guest:pub", display_name: "公众访客", role: "__public__", rls_tags: {} },
        title: "企业销售 · 公开服务台",
        payload: {
          ontology_label: "企业销售",
          role: { name: "公开服务台", public: true, sops: [] },
          inbox: { items: [] },
          shortcuts: { entities: [], write_ops: [], readonly_ops: [] },
        },
        interactions: [],
      },
    })
  );
  assert.equal(root.querySelector('[data-oo-switcher-toggle="1"]'), null, "Standalone public portal MUST NOT expose 切换身份 ▾");
  assert.equal(root.querySelector('[data-oo-society-toggle="1"]'), null, "Standalone public portal MUST NOT expose 🌐 虚拟社会");
  assert.doesNotMatch(root.textContent, /切换身份|虚拟社会|正式库/);

  // 2. P0: External mailbox surface MUST NOT expose 切换身份 ▾ or 🌐 虚拟社会 either!
  ctrl.applyToolResult(
    wrapToolResult({
      switcher_mode: "directory",
      sessions: [
        { session_id: "s_staff", ontology: "sd_demo", role: "StewardRole", role_label: "销售专员", surface: "role", actor_id: "human:lin", display_name: "林晓梅", mode: "live", world_id: "live" },
        { session_id: "s_mb", ontology: "sd_demo", role: "AuditOrgan", role_label: "审计终端", surface: "mailbox", actor_id: "organ:sun", display_name: "孙明远", mode: "live", world_id: "live" },
      ],
      card: {
        schema: "oo.card/v1",
        card_type: "mailbox",
        card_id: "card_mb_iso",
        ontology: "sd_demo",
        session_id: "s_mb",
        mode: "live",
        clock_now: "2026-12-30T08:31:00Z",
        actor: { actor_id: "organ:sun", display_name: "孙明远", role: "AuditOrgan", rls_tags: {} },
        title: "审计终端（收件箱）",
        payload: { target: { name: "AuditOrgan", display_name: "审计终端" }, active: { items: [] }, history: { items: [] } },
        interactions: [],
      },
    })
  );
  assert.equal(root.querySelector('[data-oo-switcher-toggle="1"]'), null, "Mailbox surface MUST NOT expose 切换身份 ▾");
  assert.equal(root.querySelector('[data-oo-society-toggle="1"]'), null, "Mailbox surface MUST NOT expose 🌐 虚拟社会");

  // 3. P1-1: All-default create button & row action (has_extra_required=false, has_editable_params=true) MUST open form (form_only: true), NEVER auto-commit!
  calls.length = 0;
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "entity",
        card_id: "card_pol_tbl",
        ontology: "sd_demo",
        session_id: "s_staff",
        mode: "live",
        clock_now: "2026-12-30T08:32:00Z",
        actor: { actor_id: "human:lin", display_name: "林晓梅", role: "StewardRole", rls_tags: {} },
        title: "策略参数 列表（1 条）",
        payload: {
          view: "table",
          entity_type: "ControlPolicy",
          primary_key_field: "policy_id",
          columns: [{ name: "policy_id", label: "策略编号" }],
          rows: [{ policy_id: "POL-001" }],
          create_actions: [
            { action: "PolicySvc.create_policy", label: "创建策略", style: "primary", requires_confirm: false, is_creation: true, has_extra_required: false, has_editable_params: true },
          ],
          row_actions: {
            "POL-001": [
              { action: "PolicySvc.update_policy", label: "调整策略", style: "primary", requires_confirm: false, prefill: { policy_id: "POL-001" }, has_extra_required: false, has_editable_params: true },
            ],
          },
        },
        interactions: [],
      },
    })
  );
  await root.querySelector('[data-oo-table-create="PolicySvc.create_policy"]').dispatch("click");
  await root.querySelector('[data-oo-row-action="PolicySvc.update_policy"]').dispatch("click");
  assert.equal(calls.length, 2);
  assert.equal(calls[0].name, "dry_run_action");
  assert.equal(calls[0].arguments.form_only, true, "All-default [+ Create] MUST open form_only: true, never auto-commit");
  assert.equal(calls[1].name, "dry_run_action");
  assert.equal(calls[1].arguments.form_only, true, "All-default row action with editable defaults MUST open form_only: true");

  // 4. P1-2: Readonly service '修改参数重试' failure MUST wipe prior customer's query result table immediately!
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_type: "service",
        card_id: "card_ro_prev",
        ontology: "sd_demo",
        session_id: "s_pub",
        mode: "live",
        clock_now: "2026-12-30T08:33:00Z",
        actor: { actor_id: "guest:pub", display_name: "公众访客", role: "__public__", rls_tags: {} },
        title: "只读查询 · 客户账单查询",
        payload: {
          phase: "readonly_result",
          target: { name: "PublicSvc.lookup_bill", readonly: true, description: "客户账单查询" },
          params: { customer_code: "CUS-001", verify_code: "991A" },
          input_schema: {
            type: "object",
            required: ["customer_code", "verify_code"],
            properties: {
              customer_code: { type: "string", description: "客户编号" },
              verify_code: { type: "string", description: "核验码" },
            },
          },
          return_value: [{ doc_no: "INV-SECRET-991A", amount: "88000.00" }],
        },
        interactions: [],
      },
    })
  );
  assert.match(root.textContent, /INV-SECRET-991A/);
  const retryBtn = root.querySelectorAll("button").find((b) => b.textContent.includes("修改参数重试"));
  await retryBtn.dispatch("click");
  const inputs = root.querySelector("form").querySelectorAll("input");
  inputs[1].value = "0000";
  await root.querySelector("form").dispatch("submit");
  await new Promise((r) => setTimeout(r, 0));
  assert.doesNotMatch(root.textContent, /INV-SECRET-991A/, "Prior customer's query result MUST be wiped immediately on retry error!");
  assert.match(root.textContent, /验证码不匹配/);
});

test("Virtual Society UI: restrained 🗑 删除 button requires 2-step confirmation and refreshes overview upon delete_society_world", async () => {
  const calls = [];
  const bridge = {
    canSendMessage: () => false,
    callServerTool: async (req) => {
      calls.push(req);
      if (req.name === "world_ops" && req.arguments?.op === "delete_society_world") {
        return wrapToolResult({
          deleted: { instance_id: "corp_huatai", display_name: "华泰智能", revoked_count: 2, removed_dir: true },
          closed_sessions: [],
          sessions: [],
          society: {
            society_id: "default",
            name: "默认虚拟社会",
            individual_hosts: [],
            individuals: [],
            enterprises: [],
            institutions: [],
            bindings: [],
            revocations: [{ revocation_id: "CRL-1", binding_id: "B-1", reason: "主动注销" }],
            counts: { individuals: 0, individual_hosts: 0, enterprises: 0, institutions: 0, active_bindings: 0 },
          },
        });
      }
      return wrapToolResult({ ok: true });
    },
  };
  const { doc, root } = createFakeDoc();
  const ctrl = createM0CardController({ root, doc, bridge });
  ctrl.applyToolResult(
    wrapToolResult({
      switcher_mode: "directory",
      sessions: [],
      society: {
        society_id: "default",
        name: "默认虚拟社会",
        individual_hosts: [],
        individuals: [],
        enterprises: [
          {
            instance_id: "corp_huatai",
            world_uri: "world://erp_sd/corp_huatai",
            display_name: "华泰智能",
            category: "enterprise",
            ontology_name: "erp_sd",
            ontology_ids: ["workspace:erp_sd"],
            roles: [{ name: "SdStewardRole", label: "销售专员" }],
            public_roles: [],
            public_services: [],
            active_bindings_count: 2,
          },
        ],
        institutions: [],
        bindings: [],
        revocations: [],
        counts: { individuals: 0, individual_hosts: 0, enterprises: 1, institutions: 0, active_bindings: 2 },
      },
    })
  );

  // 1. Delete button exists, confirm box hidden initially
  const delBtn = root.querySelector('[data-oo-delete-world="corp_huatai"]');
  assert.ok(delBtn, "World card must expose restrained 🗑 删除 button");
  assert.equal(root.querySelector('[data-oo-delete-confirm-box="corp_huatai"]'), null);

  // 2. First click opens inline 2-step confirmation WITHOUT calling server yet
  await delBtn.dispatch("click");
  assert.equal(calls.length, 0, "Clicking 🗑 删除 must NOT delete immediately without confirmation");
  const cBox = root.querySelector('[data-oo-delete-confirm-box="corp_huatai"]');
  assert.ok(cBox && cBox.textContent.includes("华泰智能") && cBox.textContent.includes("自动吊销"));

  // 3. Clicking 取消 dismisses confirm box with zero server calls
  await root.querySelector('[data-oo-delete-cancel="corp_huatai"]').dispatch("click");
  assert.equal(root.querySelector('[data-oo-delete-confirm-box="corp_huatai"]'), null);
  assert.equal(calls.length, 0);

  // 4. Click 🗑 删除 -> 确认永久删除 calls world_ops(op="delete_society_world") & updates overview immediately
  await root.querySelector('[data-oo-delete-world="corp_huatai"]').dispatch("click");
  await root.querySelector('[data-oo-delete-confirm="corp_huatai"]').dispatch("click");
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(calls.length, 1);
  assert.equal(calls[0].name, "world_ops");
  assert.equal(calls[0].arguments.op, "delete_society_world");
  assert.equal(calls[0].arguments.instance_id, "corp_huatai");
  assert.equal(root.querySelector('[data-oo-society-world="corp_huatai"]'), null, "Deleted world card must disappear immediately");
  assert.match(root.textContent, /🏢 法人与企业 0/);
  assert.match(root.textContent, /已永久删除「华泰智能」/);
  assert.match(root.textContent, /已自动吊销 2 条跨世界绑定/);
});

test("Outer host society_overview push escapes sealed mailbox cleanly and pauses focus polling", async () => {
  const { doc, root } = createFakeDoc();
  const pollCalls = [];
  const bridge = {
    callServerTool: async (req) => {
      pollCalls.push(req);
      return wrapToolResult({
        unchanged: false,
        focus_seq: 99,
        card: {
          schema: "oo.card/v1",
          card_id: "card-mb-yank",
          card_type: "mailbox",
          ontology: "demo",
          mode: "live",
          session_id: "sid-mb-1",
          title: "受限收件箱",
          actor: { actor_id: "organ:qc_1", role: "QCOrgan", display_name: "林致远" },
          payload: { inbox: { open_count: 0, items: [] } },
        },
      });
    },
    canSendMessage: () => false,
  };
  const ctrl = createM0CardController({ root, doc, bridge });
  // 1. Land inside a strictly sealed mailbox (society: null -> zero 🌐 虚拟社会 inside card!)
  ctrl.applyToolResult(
    wrapToolResult({
      switcher_mode: "directory",
      active_session_id: "sid-mb-1",
      society: null,
      sessions: [
        { session_id: "sid-role-1", ontology: "demo", surface: "role", role: "Clerk", display_name: "内部员工", mode: "live" },
        { session_id: "sid-mb-1", ontology: "demo", surface: "mailbox", role: "QCOrgan", display_name: "林致远", mode: "live" },
      ],
      card: {
        schema: "oo.card/v1",
        card_id: "card-mb-1",
        card_type: "mailbox",
        ontology: "demo",
        mode: "live",
        session_id: "sid-mb-1",
        title: "独立质检官终端",
        actor: { actor_id: "organ:qc_1", role: "QCOrgan", display_name: "林致远" },
        payload: { inbox: { open_count: 0, items: [] } },
      },
    })
  );
  assert.equal(root.querySelector('[data-oo-society-toggle="1"]'), null, "Sealed mailbox card MUST NOT expose 🌐 虚拟社会");

  // 2. Outer --society-only host pushes session-less world_ops(op="society_overview") result (non-empty sessions, no card)
  ctrl.applyToolResult(
    wrapToolResult({
      switcher_mode: "directory",
      sessions: [
        { session_id: "sid-role-1", ontology: "demo", surface: "role", role: "Clerk", display_name: "内部员工", mode: "live" },
        { session_id: "sid-mb-1", ontology: "demo", surface: "mailbox", role: "QCOrgan", display_name: "林致远", mode: "live" },
      ],
      society: {
        society_id: "default",
        counts: { individuals: 0, individual_hosts: 0, enterprises: 1, institutions: 0, active_bindings: 0 },
        individuals: [],
        individual_hosts: [],
        enterprises: [
          { instance_id: "corp_a", display_name: "华泰智能", ontology_ids: ["workspace:demo"], world_uri: "world://demo/corp_a", status: "active" },
        ],
        institutions: [],
        bindings: [],
        revocations: [],
      },
    })
  );
  assert.ok(root.querySelector('[data-oo-society-panel="1"]'), "Outer society_overview push MUST open Virtual Society Console even when sessions > 0");
  assert.equal(root.querySelector(".oo-switcher-wrap"), null, "No stale mailbox switcher bar may linger above society console");

  // 3. Background focus polling MUST stay paused on Virtual Society Console so it never yanks back to mailbox!
  const pollRes = await ctrl.pollFocus();
  assert.equal(pollRes, null);
  assert.equal(pollCalls.length, 0);
  assert.ok(root.querySelector('[data-oo-society-panel="1"]'));
});

test("Declared KPI strip renders clickable button for kpi_entity and non-clickable static card without entity", async () => {
  const { doc, root } = createFakeDoc();
  const calls = [];
  const bridge = {
    callServerTool: async (req) => {
      calls.push(req);
      return wrapToolResult({ ok: true });
    },
    canSendMessage: () => false,
  };
  const ctrl = createM0CardController({ root, doc, bridge });
  ctrl.applyToolResult(
    wrapToolResult({
      switcher_mode: "directory",
      active_session_id: "sid-kpi-1",
      sessions: [{ session_id: "sid-kpi-1", ontology: "demo", surface: "role", role: "Director", display_name: "主管", mode: "live" }],
      card: {
        schema: "oo.card/v1",
        card_id: "card-kpi-1",
        card_type: "role",
        ontology: "demo",
        mode: "live",
        session_id: "sid-kpi-1",
        title: "主管工作台",
        actor: { actor_id: "human:dir", role: "Director", display_name: "主管" },
        payload: {
          role: { name: "Director", display_name: "主管", sops: [] },
          dashboard: {
            world_display_name: "指标测试域",
            nav_groups: [],
            has_inbox_nav: false,
            inbox_count: 0,
            onboarding: null,
            kpi_strip: [
              { label: "累计金额", value: "1022.00", formatted_value: "¥1,022.00", kind: "money", entity: "RegionCase", entity_label: "区域业务单", where: {}, subtitle: "查看区域业务单", source: "declared" },
              { label: "完结率", value: "85", formatted_value: "85%", kind: "number", entity: "", entity_label: "", where: {}, subtitle: "", source: "declared" },
            ],
            active_queues: [],
            total_live_docs: 0,
            primary_actions: [],
            other_write_actions: [],
            secondary_readonly: [],
          },
        },
      },
    })
  );

  const clickCard = root.querySelector('[data-oo-wb-kpi="累计金额"]');
  const staticCard = root.querySelector('[data-oo-wb-kpi="完结率"]');
  assert.ok(clickCard && clickCard.tagName === "BUTTON" && clickCard.getAttribute("data-oo-wb-kpi-entity") === "RegionCase");
  assert.ok(staticCard && staticCard.tagName === "DIV" && staticCard.className.includes("oo-wb-kpi-static"));

  await staticCard.dispatch("click");
  assert.equal(calls.length, 0, "Static KPI without kpi_entity must not invoke server tools on click");

  await clickCard.dispatch("click");
  assert.equal(calls.length, 1);
  assert.equal(calls[0].name, "query_objects");
  assert.equal(calls[0].arguments.entity, "RegionCase");
  assert.equal(calls[0].arguments.view_mode, "table");
});

test("Virtual Society UI renders 4-column macro_kpis strip (with amber alert) and sanitized clearing_flows section", async () => {
  const { doc, root } = createFakeDoc();
  const bridge = { callServerTool: async () => wrapToolResult({ ok: true }), canSendMessage: () => false };
  const ctrl = createM0CardController({ root, doc, bridge });
  ctrl.applyToolResult(
    wrapToolResult({
      switcher_mode: "directory",
      sessions: [],
      society: {
        society_id: "default",
        name: "默认虚拟社会",
        individual_hosts: [],
        individuals: [],
        enterprises: [
          { instance_id: "ent_a", display_name: "星海实体", ontology_name: "demo", world_uri: "world://demo/ent_a" },
        ],
        institutions: [],
        bindings: [],
        revocations: [],
        counts: { individuals: 1, individual_hosts: 0, enterprises: 1, institutions: 0, active_bindings: 1 },
        macro_kpis: [
          { label: "社会主体总数", value: "2", formatted_value: "2 个", subtitle: "1 企业 · 1 自然人 · 0 机构", kind: "number", alert: false },
          { label: "活跃跨世界绑定", value: "1", formatted_value: "1 条", subtitle: "0 待确认 · 0 次权威吊销", kind: "number", alert: false },
          { label: "跨世界已清算总额", value: "100.00", formatted_value: "¥100.00", subtitle: "2 笔资金 · 共 3 笔已达", kind: "money", alert: false },
          { label: "在途清算金额", value: "120.00", formatted_value: "¥120.00", subtitle: "1 笔在途 · 0 笔拒收退回", kind: "money", alert: true },
        ],
        clearing_flows: [
          {
            message_id: "MSG-1",
            from_world_uri: "world://demo/ent_a",
            to_world_uri: "world://demo/p_1",
            from_display_name: "星海实体",
            to_display_name: "陈明远",
            flow_direction: "push",
            payer_world_uri: "world://demo/ent_a",
            payee_world_uri: "world://demo/p_1",
            payer_display_name: "星海实体",
            payee_display_name: "陈明远",
            operation: "settle",
            status: "delivered",
            amount: "68.50",
            created_at: "2026-12-30T12:00:00+00:00",
            updated_at: "2026-12-30T12:00:05+00:00",
          },
          {
            message_id: "MSG-PULL",
            from_world_uri: "world://demo/ent_a",
            to_world_uri: "world://demo/p_1",
            from_display_name: "星海实体",
            to_display_name: "陈明远",
            flow_direction: "pull",
            payer_world_uri: "world://demo/p_1",
            payee_world_uri: "world://demo/ent_a",
            payer_display_name: "陈明远",
            payee_display_name: "星海实体",
            operation: "pull_debit",
            status: "delivered",
            amount: "31.50",
            created_at: "2026-12-30T12:00:30+00:00",
            updated_at: "2026-12-30T12:00:35+00:00",
          },
          {
            message_id: "MSG-2",
            from_world_uri: "world://demo/p_1",
            to_world_uri: "world://demo/ent_a",
            from_display_name: "陈明远",
            to_display_name: "星海实体",
            flow_direction: "push",
            payer_world_uri: "world://demo/p_1",
            payee_world_uri: "world://demo/ent_a",
            payer_display_name: "陈明远",
            payee_display_name: "星海实体",
            operation: "settle",
            status: "pending",
            amount: "120.00",
            created_at: "2026-12-30T12:01:00+00:00",
            updated_at: "2026-12-30T12:01:00+00:00",
          },
        ],
      },
    })
  );

  const macroStrip = root.querySelector('[data-oo-society-macro-kpis="1"]');
  assert.ok(macroStrip, "Society panel must render macro_kpis strip");
  const kpiInTransit = root.querySelector('[data-oo-society-kpi="在途清算金额"]');
  assert.ok(kpiInTransit && kpiInTransit.className.includes("oo-soc-kpi-alert"), "alert=true KPI must carry amber alert class");
  assert.match(macroStrip.textContent, /¥100\.00/);
  assert.match(macroStrip.textContent, /2 笔资金 · 共 3 笔已达/);
  assert.match(macroStrip.textContent, /¥120\.00/);

  const flowsSec = root.querySelector('[data-oo-society-clearing-flows="1"]');
  assert.ok(flowsSec, "Society panel must render clearing flows section");
  const f1 = root.querySelector('[data-oo-clearing-flow="MSG-1"]');
  const fPull = root.querySelector('[data-oo-clearing-flow="MSG-PULL"]');
  const f2 = root.querySelector('[data-oo-clearing-flow="MSG-2"]');
  assert.ok(f1 && f1.textContent.includes("星海实体 → 陈明远") && f1.textContent.includes("¥68.50") && f1.textContent.includes("已清算"));
  assert.ok(fPull && fPull.textContent.includes("陈明远 → 星海实体") && fPull.textContent.includes("¥31.50") && fPull.textContent.includes("已清算"), "Pull clearing flow MUST display net payer -> payee direction");
  assert.ok(f2 && f2.textContent.includes("陈明远 → 星海实体") && f2.textContent.includes("¥120.00") && f2.textContent.includes("在途待清算"));
});

test("Virtual Society UI renders negotiation_threads section and opens exact thread on 查看/接管对话", async () => {
  const { doc, root } = createFakeDoc();
  const calls = [];
  const bridge = {
    callServerTool: async (req) => {
      calls.push(req);
      if (req.name === "world_ops" && req.arguments?.op === "counter_list_threads") {
        return wrapToolResult({
          target_display_name: "乙精密制造",
          threads: [
            {
              thread_id: "CHAT-NEG-1",
              target_world_uri: "world://beta/beta_co",
              public_role: "BetaFrontDesk",
              public_role_label: "对外接待柜台",
              caller_world_uri: "world://alpha/alpha_co",
              caller_display_name: "甲科技集团",
              handler_mode: "ai",
              status: "AGREED",
              turns: [
                { turn_id: "T1", seq: 1, sender_side: "caller", sender_display_name: "甲科技集团", text: "请问挂牌价是多少？", receipts: [] },
                { turn_id: "T2", seq: 2, sender_side: "counter", sender_display_name: "对外接待柜台（AI 接待）", text: "**成交单号：`ASO-001`** 已确认成交并锁扣现货。", receipts: [] },
              ],
            },
          ],
        });
      }
      if (req.name === "world_ops" && req.arguments?.op === "counter_set_mode") {
        const nextMode = req.arguments.handler_mode;
        return wrapToolResult({
          public_role: "BetaFrontDesk",
          handler_mode: nextMode,
          thread: {
            thread_id: "CHAT-NEG-1",
            target_world_uri: "world://beta/beta_co",
            public_role: "BetaFrontDesk",
            public_role_label: "对外接待柜台",
            caller_world_uri: "world://alpha/alpha_co",
            caller_display_name: "甲科技集团",
            handler_mode: nextMode,
            status: "AGREED",
          },
        });
      }
      return wrapToolResult({ ok: true });
    },
    canSendMessage: () => false,
  };
  const ctrl = createM0CardController({ root, doc, bridge });
  ctrl.applyToolResult(
    wrapToolResult({
      switcher_mode: "directory",
      sessions: [],
      society: {
        society_id: "default",
        name: "默认虚拟社会",
        individual_hosts: [],
        individuals: [],
        enterprises: [{ instance_id: "beta_co", display_name: "乙精密制造", ontology_name: "beta", world_uri: "world://beta/beta_co" }],
        institutions: [],
        bindings: [],
        revocations: [],
        clearing_flows: [],
        negotiation_threads: [
          {
            thread_id: "CHAT-NEG-1",
            caller_world_uri: "world://alpha/alpha_co",
            caller_display_name: "甲科技集团",
            target_world_uri: "world://beta/beta_co",
            target_display_name: "乙精密制造",
            public_role: "BetaFrontDesk",
            public_role_label: "对外接待柜台",
            handler_mode: "ai",
            status: "AGREED",
            turn_count: 4,
            receipts_count: 1,
            last_sender_side: "counter",
            last_text_preview: "### 成交确认 | **成交单号：`ASO-001`** 已确认成交并锁扣现货。",
            updated_at: "2026-12-30T12:15:00+00:00",
          },
        ],
        counts: { individuals: 0, individual_hosts: 0, enterprises: 1, institutions: 0, active_bindings: 0 },
      },
    })
  );

  const negSec = root.querySelector('[data-oo-society-negotiations="1"]');
  assert.ok(negSec, "Society panel must render 💬 主体间洽谈实录 section when negotiation_threads non-empty");
  const row = root.querySelector('[data-oo-negotiation-thread="CHAT-NEG-1"]');
  assert.ok(row && row.textContent.includes("甲科技集团 ↔ 乙精密制造 · 对外接待柜台"));
  assert.ok(row.textContent.includes("4 轮") && row.textContent.includes("1 份回执") && row.textContent.includes("已达成"));
  const tidBadge = row.querySelector('[data-oo-thread-id-badge="CHAT-NEG-1"]');
  assert.ok(tidBadge && tidBadge.textContent === "CHAT-NEG-1", "Thread ID must be explicitly displayed in society card");
  const prevEl = row.querySelector(".oo-soc-neg-preview");
  assert.ok(prevEl && prevEl.textContent.includes("成交单号：ASO-001") && !prevEl.textContent.includes("**") && !prevEl.textContent.includes("`") && !prevEl.textContent.includes("###") && !prevEl.textContent.includes("|"));

  const inspectBtn = root.querySelector('[data-oo-inspect-negotiation="CHAT-NEG-1"]');
  assert.ok(inspectBtn);
  await inspectBtn.dispatch("click");
  await new Promise((r) => setTimeout(r, 0));

  assert.equal(calls.length, 1);
  assert.equal(calls[0].name, "world_ops");
  assert.equal(calls[0].arguments.op, "counter_list_threads");
  assert.equal(calls[0].arguments.thread_id, "CHAT-NEG-1");
  assert.equal(calls[0].arguments.caller_world_uri, "world://alpha/alpha_co");
  assert.ok(root.querySelector('[data-oo-counter-chat="1"]'), "Inspect button must open counter chat transcript view");
  assert.ok(root.querySelector('[data-oo-chat-thread-id="CHAT-NEG-1"]'), "Chat header must explicitly show thread_id");
  assert.match(root.textContent, /已达成/);
  assert.match(root.textContent, /🤖 AI 接待/);
  assert.match(root.textContent, /请问挂牌价是多少？/);
  assert.equal(root.querySelector('[data-oo-counter-input="1"]').disabled, false, "AGREED thread must stay open for follow-up messages");

  // Inline toggle button switches AI -> Human via counter_set_mode and updates header pill immediately!
  const toggleBtn = root.querySelector('[data-oo-counter-mode-toggle="human"]');
  assert.ok(toggleBtn && toggleBtn.textContent.includes("切换人工接管"));
  await toggleBtn.dispatch("click");
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(calls.length, 2);
  assert.equal(calls[1].arguments.op, "counter_set_mode");
  assert.equal(calls[1].arguments.world_uri, "world://beta/beta_co");
  assert.equal(calls[1].arguments.public_role, "BetaFrontDesk");
  assert.equal(calls[1].arguments.thread_id, "CHAT-NEG-1");
  assert.equal(calls[1].arguments.handler_mode, "human");
  assert.match(root.textContent, /👤 人工接管/);
  assert.ok(root.querySelector('[data-oo-counter-mode-toggle="ai"]'), "Button must flip to 切回 AI 值守 after switching to human");
});

test("Enterprise 3-piece UI: CSV/Excel export, two-phase batch import, AttachmentRef upload/chip, and A4 Print button", async () => {
  const { doc, root } = createFakeDoc();
  const calls = [];
  const bridge = {
    canSendMessage: () => true,
    callServerTool: async (req) => {
      calls.push(req);
      const op = req.arguments && req.arguments.op;
      if (req.name === "world_ops" && op === "export_tabular") {
        return wrapToolResult({
          entity: "Voucher",
          format: req.arguments.format,
          filename: `凭证.${req.arguments.format}`,
          mime_type: "text/csv",
          row_count: 1,
          content_base64: Buffer.from("id,name\nV-1,测试\n", "utf8").toString("base64"),
        });
      }
      if (req.name === "world_ops" && op === "import_tabular") {
        if (req.arguments.dry_run) {
          return wrapToolResult({
            mode: "dry_run",
            total: 1,
            succeeded: 1,
            failed: 0,
            committed: false,
            rows: [{ row_num: 2, ok: true, params: { vid: "V-2" } }],
          });
        }
        return wrapToolResult({
          mode: "commit",
          total: 1,
          succeeded: 1,
          failed: 0,
          committed: true,
          rows: [{ row_num: 2, ok: true, params: { vid: "V-2" } }],
        });
      }
      if (req.name === "world_ops" && op === "upload_attachment") {
        return wrapToolResult({
          attachment: {
            attachment_id: "ATT-999",
            filename: "receipt.png",
            content_type: "image/png",
            size_bytes: 2048,
            sha256: "abc",
          },
        });
      }
      if (req.name === "world_ops" && op === "get_attachment") {
        return wrapToolResult({
          attachment_id: "ATT-999",
          filename: "receipt.png",
          content_type: "image/png",
          size_bytes: 2048,
          content_base64: "iVBORw0KGgo=",
        });
      }
      if (req.name === "world_ops" && op === "render_print_doc") {
        return wrapToolResult({
          entity: "Voucher",
          pk: "V-1",
          title: "凭证 · V-1",
          html: "<html><body><h1>凭证 V-1</h1></body></html>",
        });
      }
      return wrapToolResult({ ok: true, data: {} });
    },
  };
  const ctrl = createM0CardController({ root, doc, bridge });

  // 1. Entity Table card exposes CSV/Excel export & Batch Import drawer
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_id: "ent-tbl-1",
        card_type: "entity",
        title: "凭证列表",
        ontology: "demo",
        session_id: "s1",
        mode: "live",
        actor: { actor_id: "u1", role: "Clerk", rls_tags: {} },
        payload: {
          view: "table",
          entity_type: "Voucher",
          entity_label: "凭证",
          primary_key_field: "vid",
          columns: [
            { name: "vid", label: "单号", type: "str", masked: false },
            { name: "att", label: "附件", type: "AttachmentRef", masked: false },
          ],
          rows: [
            {
              vid: "V-1",
              att: { attachment_id: "ATT-999", filename: "receipt.png", content_type: "image/png", size_bytes: 2048 },
            },
          ],
          create_actions: [{ action: "create_voucher", label: "新建凭证", description: "新建凭证" }],
        },
        interactions: [],
      },
    })
  );

  const csvBtn = root.querySelector('[data-oo-export-csv="Voucher"]');
  const xlsxBtn = root.querySelector('[data-oo-export-xlsx="Voucher"]');
  const impOpen = root.querySelector('[data-oo-import-open="Voucher"]');
  const attChipTbl = root.querySelector('[data-oo-attachment-id="ATT-999"]');
  assert.ok(csvBtn, "csvBtn missing");
  assert.ok(xlsxBtn, "xlsxBtn missing");
  assert.ok(impOpen, "impOpen missing");
  assert.ok(attChipTbl, "attChipTbl missing");

  await csvBtn.dispatch("click");
  await xlsxBtn.dispatch("click");
  assert.ok(calls.some((c) => c.arguments.op === "export_tabular" && c.arguments.format === "csv"));
  assert.ok(calls.some((c) => c.arguments.op === "export_tabular" && c.arguments.format === "xlsx"));

  // Open import drawer, attach fake CSV file, run dry_run preview, then atomic commit
  await impOpen.dispatch("click");
  const fileInp = root.querySelector('[data-oo-import-file="Voucher"]');
  fileInp.files = [{ name: "batch.csv", text: async () => "单号\nV-2\n" }];
  await fileInp.dispatch("change");
  await new Promise((r) => setTimeout(r, 0));
  const prevBtn = root.querySelector('[data-oo-import-preview="Voucher"]');
  const commitBtn = root.querySelector('[data-oo-import-commit="Voucher"]');
  assert.equal(commitBtn.disabled, true, "Commit button must remain disabled until dry_run preview passes");
  await prevBtn.dispatch("click");
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(commitBtn.disabled, false, "Commit button unlocks after clean dry_run preview");
  await commitBtn.dispatch("click");
  await new Promise((r) => setTimeout(r, 0));
  assert.ok(calls.some((c) => c.arguments.op === "import_tabular" && c.arguments.dry_run === false && c.arguments.atomic === true));

  // 2. Entity Detail card renders AttachmentRef preview modal & A4 Print button
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_id: "ent-det-1",
        card_type: "entity",
        title: "凭证 · V-1",
        ontology: "demo",
        session_id: "s1",
        mode: "live",
        actor: { actor_id: "u1", role: "Clerk", rls_tags: {} },
        payload: {
          view: "detail",
          entity_type: "Voucher",
          entity_label: "凭证",
          primary_key_field: "vid",
          primary_key: "V-1",
          fields: [
            { name: "vid", label: "单号", value: "V-1", masked: false },
            {
              name: "att",
              label: "附件",
              value: { attachment_id: "ATT-999", filename: "receipt.png", content_type: "image/png", size_bytes: 2048 },
              masked: false,
            },
          ],
          available_actions: [],
        },
        interactions: [],
      },
    })
  );

  const detChip = root.querySelector('[data-oo-attachment-id="ATT-999"]');
  assert.ok(detChip);
  await detChip.dispatch("click");
  await new Promise((r) => setTimeout(r, 0));
  assert.ok(root.querySelector('[data-oo-att-preview-modal="ATT-999"]'), "Clicking image attachment chip opens inline preview modal");

  const printBtn = root.querySelector('[data-oo-print-doc="Voucher:V-1"]');
  assert.ok(printBtn, "Detail card must render 🖨 打印 / 导出 PDF button");
  await printBtn.dispatch("click");
  await new Promise((r) => setTimeout(r, 0));
  assert.ok(calls.some((c) => c.arguments.op === "render_print_doc" && c.arguments.pk === "V-1"));
  assert.ok(root.querySelector('[data-oo-print-modal="V-1"]'), "Print button renders preview modal fallback in headless env");

  // 3. Service form renders x-oo-attachment upload widget & uploads via world_ops
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_id: "svc-att-1",
        card_type: "service",
        title: "上传附件表单",
        ontology: "demo",
        session_id: "s1",
        mode: "live",
        actor: { actor_id: "u1", role: "Clerk", rls_tags: {} },
        payload: {
          phase: "form",
          target: { name: "create_voucher", description: "新建凭证", readonly: false },
          input_schema: {
            type: "object",
            properties: {
              receipt_file: { type: "object", description: "发票附件", "x-oo-attachment": true, format: "oo-attachment" },
            },
          },
          params: {},
        },
        interactions: [],
      },
    })
  );
  const attInp = root.querySelector('[data-oo-att-file="receipt_file"]');
  assert.ok(attInp, "x-oo-attachment field must render file upload input");
  attInp.files = [{ name: "receipt.png", type: "image/png", text: async () => "fake" }];
  await attInp.dispatch("change");
  await new Promise((r) => setTimeout(r, 0));
  assert.ok(calls.some((c) => c.arguments.op === "upload_attachment" && c.arguments.filename === "receipt.png"));
  assert.match(root.textContent, /receipt\.png/);
});

test("Standalone prod web ratchet: SOP drawer opens even when hideSessionBar=true and hides live-DB jargon badge", async () => {
  const { doc, root } = createFakeDoc();
  const bridge = {
    canSendMessage: () => false,
    callServerTool: async () => wrapToolResult({ ok: true, data: {} }),
  };
  const ctrl = createM0CardController({ root, doc, bridge });
  ctrl.setHostOptions({ hideSessionBar: true });
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_id: "role-prod-1",
        card_type: "role",
        title: "财务专员工作台",
        ontology: "expense",
        ontology_label: "费用报销",
        session_id: "s-prod",
        mode: "live",
        actor: { actor_id: "emp:1", role: "Clerk", display_name: "张华", rls_tags: {} },
        payload: {
          role: {
            name: "Clerk",
            display_name: "财务专员",
            sops: [{ name: "guide", trigger: "日常费用报销", instructions: "请先上传发票附件再提交审核。" }],
          },
          dashboard: { kpis: [], pending_table: null, global_actions: [], secondary_readonly: [] },
          entities: ["Voucher"],
          entity_labels: { Voucher: "报销单" },
          entity_counts: { Voucher: 0 },
          inbox: { count: 0, items: [] },
          write_ops: [],
          readonly_ops: [],
        },
        interactions: [],
      },
    })
  );
  assert.doesNotMatch(root.textContent, /正式库/, "Standalone prod host with hideSessionBar=true must not expose 正式库 badge");
  assert.doesNotMatch(root.textContent, /同步当前状态到对话/, "Standalone prod host without message capability must hide chat sync button");
  const sopBtn = root.querySelector('[data-oo-sop-toggle="1"]');
  assert.ok(sopBtn, "Home card must render ? 岗位指引 button");
  await sopBtn.dispatch("click");
  assert.match(root.textContent, /请先上传发票附件再提交审核/, "Clicking ? 岗位指引 must render SOP drawer even when hideSessionBar=true");
});

test("R2 print modal ratchet: Print button never spawns ghost window.open tab and renders single clean modal", async () => {
  const { doc, root } = createFakeDoc();
  const prevOpen = globalThis.open;
  let openCalls = 0;
  globalThis.open = () => {
    openCalls += 1;
    return null;
  };
  try {
    const bridge = {
      canSendMessage: () => false,
      callServerTool: async ({ name, arguments: args }) => {
        if (name === "world_ops" && args.op === "render_print_doc") {
          return wrapToolResult({ title: "费用报销单 · EXP-002", html: "<html><body>A4</body></html>" });
        }
        return wrapToolResult({ ok: true, data: {} });
      },
    };
    const ctrl = createM0CardController({ root, doc, bridge });
    ctrl.applyToolResult(
      wrapToolResult({
        card: {
          schema: "oo.card/v1",
          card_id: "ent-detail-print",
          card_type: "entity",
          title: "报销单详情",
          ontology: "expense",
          session_id: "s1",
          mode: "live",
          actor: { actor_id: "u1", role: "FinanceClerk", rls_tags: { branch: "SH" } },
          payload: {
            view: "detail",
            entity_type: "ExpenseVoucher",
            primary_key: "EXP-002",
            fields: [{ name: "voucher_id", label: "单号" }],
            item: { voucher_id: "EXP-002" },
            related_tables: [],
            available_actions: [],
          },
          interactions: [],
        },
      })
    );
    const prBtn = root.querySelector('[data-oo-print-doc="ExpenseVoucher:EXP-002"]');
    assert.ok(prBtn);
    await prBtn.dispatch("click");
    await new Promise((r) => setTimeout(r, 0));
    assert.equal(openCalls, 0, "Print button must NOT call window.open('', '_blank') which spawns a ghost blank tab");
    const modal = root.querySelector('[data-oo-print-modal="EXP-002"]');
    assert.ok(modal, "Must open inline print preview modal");
    assert.match(modal.textContent, /立即打印/);
    assert.match(modal.textContent, /下载打印页/);
  } finally {
    globalThis.open = prevOpen;
  }
});

test("P2/P3 polish ratchets: RLS value Chinese label, hidden locked RLS facet, Chinese file picker, and instant sidebar sync on batch import", async () => {
  const { doc, root } = createFakeDoc();
  const bridge = {
    canSendMessage: () => false,
    callServerTool: async ({ name, arguments: args }) => {
      if (name === "world_ops" && args.op === "import_tabular") {
        if (args.dry_run) {
          return wrapToolResult({ total: 2, succeeded: 2, failed: 0, committed: false, rows: [{ row_num: 2, ok: true }, { row_num: 3, ok: true }] });
        }
        return wrapToolResult({
          total: 2,
          succeeded: 2,
          failed: 0,
          committed: true,
          rows: [{ row_num: 2, ok: true }, { row_num: 3, ok: true }],
          role_dashboard_meta: {
            dashboard: {
              world_display_name: "星河实业",
              total_live_docs: 3,
              nav_groups: [{ kind: "document", label: "业务单据", items: [{ entity: "Voucher", label: "费用报销单", count: 3 }] }],
            },
            sops: [],
          },
        });
      }
      return wrapToolResult({ ok: true, data: {} });
    },
  };
  const ctrl = createM0CardController({ root, doc, bridge });
  // Seed initial role dashboard cache with count=1
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_id: "ent-tbl-p2",
        card_type: "entity",
        title: "费用报销单 列表",
        ontology: "expense",
        session_id: "s-p2",
        mode: "live",
        actor: {
          actor_id: "u1",
          role: "FinanceClerk",
          display_name: "张华",
          rls_tags: { branch: "SH" },
          rls_labels: { branch: "所属分公司" },
          rls_value_labels: { branch: "上海分公司" },
        },
        payload: {
          view: "table",
          entity_type: "Voucher",
          entity_label: "费用报销单",
          primary_key_field: "vid",
          columns: [
            { name: "vid", label: "单号", type: "str", masked: false },
            { name: "note", label: "说明", type: "str", masked: false },
          ],
          rows: [{ vid: "EXP-1", note: "" }],
          filter_facets: [
            { field: "branch", label: "所属分公司", values: ["SH", "BJ"] },
            { field: "status", label: "状态", values: ["draft", "submitted"] },
          ],
          create_actions: [{ action: "create_voucher", label: "新建报销单" }],
        },
        interactions: [],
      },
      role_dashboard_meta: {
        dashboard: {
          world_display_name: "星河实业",
          total_live_docs: 1,
          nav_groups: [{ kind: "document", label: "业务单据", items: [{ entity: "Voucher", label: "费用报销单", count: 1 }] }],
        },
        sops: [],
      },
    })
  );
  // P2-4: RLS badge uses Chinese choice label (上海分公司, not SH) & locked branch facet hidden
  assert.match(root.textContent, /数据范围：所属分公司：上海分公司/);
  assert.doesNotMatch(root.textContent, /北京分公司/, "Locked single-branch RLS facet must hide unreachable branches");
  // P3: Empty text unified to — (not （空）) & Chinese file picker button rendered
  assert.doesNotMatch(root.textContent, /（空）/);
  assert.match(root.textContent, /选择表格文件/);
  // P2-1: Batch import commit immediately updates sidebar count from 1 -> 3
  const impOpen = root.querySelector('[data-oo-import-open="Voucher"]');
  await impOpen.dispatch("click");
  const fileInp = root.querySelector('[data-oo-import-file="Voucher"]');
  fileInp.files = [{ name: "good.csv", text: async () => "title\nA\nB\n" }];
  await fileInp.dispatch("change");
  await new Promise((r) => setTimeout(r, 0));
  await root.querySelector('[data-oo-import-preview="Voucher"]').dispatch("click");
  await new Promise((r) => setTimeout(r, 0));
  await root.querySelector('[data-oo-import-commit="Voucher"]').dispatch("click");
  await new Promise((r) => setTimeout(r, 0));
  assert.match(root.textContent, /费用报销单.*3/, "Sidebar entity badge must sync immediately to 3 after atomic batch import");
});

test("Swarm #196 Bugs 6 & 7: Mailbox AttachmentRef upload widget + zero raw JSON in receipts/history/dashboard", async () => {
  const { doc, root } = createFakeDoc();
  const calls = [];
  const uploadedRef = {
    attachment_id: "ATT-DRV-01",
    filename: "driver_box.png",
    content_type: "image/png",
    size_bytes: 2048,
    sha256: "deadbeef1234567890",
  };
  const bridge = {
    canSendMessage: () => true,
    callServerTool: async (req) => {
      calls.push(req);
      if (req.name === "world_ops" && req.arguments?.op === "upload_attachment") {
        return wrapToolResult({ attachment: uploadedRef });
      }
      return wrapToolResult({ ok: true });
    },
  };
  const ctrl = createM0CardController({ root, doc, bridge });

  // 1. Bug 6: Mailbox receipt form renders file upload widget for AttachmentRef and submits AttachmentRef object
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_id: "mb-att-1",
        card_type: "mailbox",
        title: "外勤终端收件箱",
        ontology: "dispatch_demo",
        session_id: "s-mb-1",
        mode: "live",
        actor: { actor_id: "drv:w1", role: "FieldTerminal", display_name: "王师傅" },
        payload: {
          inbox: {
            items: [
              {
                item_id: "WI-001",
                status: "IN_PROGRESS",
                from_role: "Dispatcher",
                claimed_by: "drv:w1",
                claimed_by_label: "王师傅",
                summary: "请上传合规照片",
                result_schema: {
                  type: "object",
                  properties: {
                    plate_no: { type: "string", description: "车牌号" },
                    photo: {
                      anyOf: [{ $ref: "#/$defs/AttachmentRef" }, { type: "null" }],
                      description: "发车合规照片",
                      "x-oo-attachment": true,
                      format: "oo-attachment",
                    },
                  },
                  required: ["plate_no", "photo"],
                },
                actions: [
                  {
                    id: "complete_WI-001",
                    label: "提交处理回执",
                    style: "primary",
                    execution: { tool: "work_items", params: { session_id: "s-mb-1", op: "complete", item_id: "WI-001" } },
                  },
                ],
              },
            ],
          },
          history: {
            items: [
              {
                item_id: "WI-000",
                status: "COMPLETED",
                from_role: "Dispatcher",
                summary: "历史已办任务",
                result_payload: { plate_no: "沪A88888", photo: uploadedRef },
                result_field_labels: { plate_no: "车牌号", photo: "发车合规照片" },
              },
            ],
          },
        },
        interactions: [],
      },
    })
  );

  // History tab must render AttachmentRef chip instead of raw sha256 JSON!
  assert.doesNotMatch(root.textContent, /deadbeef1234567890/);
  assert.doesNotMatch(root.textContent, /"attachment_id"/);
  assert.match(root.textContent, /driver_box\.png/);

  // Open receipt form on active task -> must render file upload input (NOT plain text input!)
  const openBtn = Array.from(root.querySelectorAll("button")).find((b) => b.textContent.includes("提交处理回执"));
  assert.ok(openBtn);
  await openBtn.dispatch("click");
  const attWrap = root.querySelector('[data-oo-attachment-input="photo"]');
  assert.ok(attWrap, "Mailbox receipt form must render AttachmentRef upload widget");
  const fileInp = root.querySelector('[data-oo-att-file="photo"]');
  assert.ok(fileInp && fileInp.type === "file", "Expected input[type=file] inside mailbox receipt form");

  // Fill plate_no and upload file via mock FileReader/arrayBuffer
  const plateInp = root.querySelector('[data-oo-result-field="plate_no"]');
  plateInp.value = "沪A12345";
  fileInp.files = [
    {
      name: "driver_box.png",
      type: "image/png",
      text: async () => "PNG-MOCK",
    },
  ];
  await fileInp.dispatch("change");
  await new Promise((r) => setTimeout(r, 0));

  const form = root.querySelector("form");
  assert.ok(form);
  await form.dispatch("submit");
  await new Promise((r) => setTimeout(r, 0));

  const wiCall = calls.find((c) => c.name === "work_items" && c.arguments?.op === "complete");
  assert.ok(wiCall, "Expected work_items(op=complete) submission");
  assert.equal(wiCall.arguments.result_payload.plate_no, "沪A12345");
  assert.equal(wiCall.arguments.result_payload.photo.attachment_id, "ATT-DRV-01");
  assert.equal(wiCall.arguments.result_payload.photo.filename, "driver_box.png");

  // 2. Bug 7: Detail page green receipt banner renders clickable chip with ZERO raw JSON
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_id: "ent-det-att-1",
        card_type: "entity",
        title: "冷链运单 · CC-001",
        ontology: "dispatch_demo",
        session_id: "s-role-1",
        mode: "live",
        actor: { actor_id: "disp:1", role: "Dispatcher", display_name: "周明" },
        payload: {
          view: "detail",
          entity_type: "Shipment",
          primary_key_field: "sid",
          fields: [{ name: "sid", label: "运单号", value: "CC-001" }],
          work_item_receipts: [
            {
              item_id: "WI-001",
              status: "COMPLETED",
              claimed_by_label: "王师傅",
              fields: [
                { key: "plate_no", label: "车牌号", value: "沪A12345" },
                { key: "photo", label: "发车合规照片", value: uploadedRef },
              ],
            },
          ],
        },
        interactions: [],
      },
    })
  );
  assert.doesNotMatch(root.textContent, /deadbeef1234567890/);
  assert.doesNotMatch(root.textContent, /"attachment_id"/);
  assert.ok(root.querySelector('[data-oo-attachment-id="ATT-DRV-01"]'), "Receipt callout must render clickable attachment chip");
});

test("Swarm #200 Bugs 10C, 11 & 12: Import template button, service params actor_labels, and prod staff queue button", async () => {
  const { doc, root } = createFakeDoc();
  const calls = [];
  const bridge = {
    canSendMessage: () => false,
    callServerTool: async (req) => {
      calls.push(req);
      if (req.name === "world_ops" && req.arguments?.op === "import_template") {
        return wrapToolResult({
          action: "create_shipment",
          filename: "create_shipment_导入模板.csv",
          mime_type: "text/csv; charset=utf-8",
          content_base64: Buffer.from("\ufeff运单号,委托医药客户,协议运费(元)\r\n", "utf8").toString("base64"),
          columns: [
            { name: "shipment_id", label: "运单号", required: false, auto_generated: true },
            { name: "client_code", label: "委托医药客户", required: true, auto_generated: false },
            { name: "freight_fee", label: "协议运费(元)", required: true, auto_generated: false },
          ],
        });
      }
      if (req.name === "world_ops" && req.arguments?.op === "counter_list_threads") {
        return wrapToolResult({ threads: [], managed_public_roles: [{ role: "Desk", label: "客户柜台", waiting_count: 1 }] });
      }
      return wrapToolResult({ ok: true });
    },
  };
  const ctrl = createM0CardController({ root, doc, bridge });
  ctrl.setHostOptions({ hideSessionBar: true });

  // 1. Bug 12: Standalone prod host (hideSessionBar=true) shows 💬 接待队列 when role manages a public role
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_id: "role-prod-queue",
        card_type: "role",
        title: "大区调度员",
        ontology: "dispatch_demo",
        session_id: "s-prod-q",
        mode: "live",
        actor: { actor_id: "disp:zm", role: "Dispatcher", display_name: "周明", rls_tags: { region: "EAST" } },
        payload: {
          role: {
            name: "Dispatcher",
            display_name: "大区调度员",
            sops: [],
            managed_public_roles: [{ role: "Desk", label: "客户柜台", waiting_count: 2 }],
          },
          dashboard: { world_display_name: "星辰冷链", kpis: [], pending_table: null, global_actions: [], secondary_readonly: [] },
          entities: ["Shipment"],
          entity_labels: { Shipment: "冷链运单" },
          entity_counts: { Shipment: 1 },
          inbox: { count: 0, items: [] },
          write_ops: [],
          readonly_ops: [],
        },
        interactions: [],
      },
    })
  );
  const qBtn = root.querySelector('[data-oo-staff-queue-toggle="1"]');
  assert.ok(qBtn, "Standalone prod home header must render 💬 接待队列 button for staff managing public roles");
  assert.match(qBtn.textContent, /接待队列 \(2\)/);
  await qBtn.dispatch("click");
  await new Promise((r) => setTimeout(r, 0));
  assert.ok(root.querySelector('[data-oo-staff-queue="1"]'), "Clicking 💬 接待队列 with hideSessionBar=true must mount staff reception drawer");
  // Close drawer before proceeding to next card check
  await root.querySelector('[data-oo-staff-queue-toggle="1"]').dispatch("click");

  // 2. Bug 11: Service committed card translates actor_id via payload.actor_labels
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_id: "svc-act-lbl",
        card_type: "service",
        title: "审核派单 · 已提交",
        ontology: "dispatch_demo",
        session_id: "s-prod-q",
        mode: "live",
        actor: { actor_id: "disp:zm", role: "Dispatcher", display_name: "周明" },
        payload: {
          phase: "committed",
          target: { name: "Shipment.dispatch", description: "审核派单" },
          params: { driver_actor_id: "drv:hd_wang", note: "准时发车" },
          actor_labels: { "drv:hd_wang": "王师傅（华东冷链司机）" },
          input_schema: {
            type: "object",
            properties: {
              driver_actor_id: { type: "string", description: "指派外勤司机" },
              note: { type: "string", description: "调度备注" },
            },
          },
        },
        interactions: [],
      },
    })
  );
  assert.match(root.textContent, /王师傅（华东冷链司机）/);
  assert.doesNotMatch(root.textContent, /drv:hd_wang/);

  // 3. Bug 10C: Batch import drawer renders 📄 下载导入模板 button & fetches template
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_id: "ent-tbl-tpl",
        card_type: "entity",
        title: "冷链运单 列表",
        ontology: "dispatch_demo",
        session_id: "s-prod-q",
        mode: "live",
        actor: { actor_id: "disp:zm", role: "Dispatcher", display_name: "周明" },
        payload: {
          view: "table",
          entity_type: "Shipment",
          entity_label: "冷链运单",
          primary_key_field: "shipment_id",
          columns: [{ name: "shipment_id", label: "运单号", type: "str", masked: false }],
          rows: [],
          create_actions: [{ action: "create_shipment", label: "新建运单" }],
        },
        interactions: [],
      },
    })
  );
  await root.querySelector('[data-oo-import-open="Shipment"]').dispatch("click");
  const tplBtn = root.querySelector('[data-oo-import-template="Shipment"]');
  assert.ok(tplBtn, "Batch import drawer must expose 📄 下载导入模板 button");
  await tplBtn.dispatch("click");
  await new Promise((r) => setTimeout(r, 0));
  assert.ok(calls.some((c) => c.name === "world_ops" && c.arguments?.op === "import_template"));
  assert.match(root.textContent, /必填列：委托医药客户、协议运费\(元\)/);
  assert.match(root.textContent, /自动编号列（留空自动顺延）：运单号/);
});

test("5-Way Eval M2 UI ratchets: DEF-P1-08 wide action col CSS, DEF-P1-09 chat overlay reset on pushCard, DEF-P1-10 masked draft preserved on reject", async () => {
  // 1. DEF-P1-08: styles.css never clamps td.oo-wb-act-cell to 195px and prevents vertical wrap on queue buttons
  const fs = await import("node:fs");
  const cssPath = new URL("../src/styles.css", import.meta.url);
  const cssText = fs.readFileSync(cssPath, "utf-8");
  assert.match(cssText, /\.oo-table\.oo-table-entity td:not\(\.oo-wb-act-cell\)\s*\{\s*max-width:\s*195px;/);
  assert.match(cssText, /\.oo-table\.oo-table-entity td\.oo-wb-act-cell\s*\{[^}]*max-width:\s*none;[^}]*overflow:\s*visible;/);
  assert.match(cssText, /\.oo-wb-queue-table \.oo-btn\s*\{[^}]*white-space:\s*nowrap;/);

  // 2. DEF-P1-09: pushCard resets open CounterChat & StaffQueue overlays so switching sessions/sandbox never locks on chat
  const { doc, root } = createFakeDoc();
  let rejectNext = true;
  const bridge = {
    canSendMessage: () => false,
    callServerTool: async (req) => {
      if (req.name === "dry_run_action" && rejectNext) {
        rejectNext = false;
        return {
          isError: true,
          structuredContent: {
            ok: false,
            error: "INVALID_AMOUNT",
            message: "金额必须大于 0",
            card: {
              schema: "oo.card/v1",
              card_id: "svc-rej-masked",
              card_type: "service",
              title: "新建记录 · 校验未通过",
              ontology: "generic_ops",
              session_id: "s-ui-1",
              mode: "live",
              actor: { actor_id: "op:1", role: "Operator", display_name: "张专员" },
              payload: {
                phase: "rejected",
                error: { code: "INVALID_AMOUNT", message: "金额必须大于 0" },
                target: { name: "OpsSvc.create", description: "新建记录", readonly: false },
                params: { contact_phone: "***", amount: "0.00" },
                input_schema: {
                  type: "object",
                  properties: {
                    contact_phone: { type: "string", description: "联系电话", "x-oo-masked": true },
                    amount: { type: "string", format: "decimal", description: "金额" },
                  },
                  required: ["contact_phone", "amount"],
                },
              },
              interactions: [],
            },
          },
          content: [{ type: "text", text: "{}" }],
        };
      }
      if (req.name === "dry_run_action") {
        return wrapToolResult({
          card: {
            schema: "oo.card/v1",
            card_id: "svc-dry-ok",
            card_type: "service",
            title: "预演通过",
            ontology: "generic_ops",
            session_id: "s-ui-1",
            mode: "live",
            actor: { actor_id: "op:1", role: "Operator", display_name: "张专员" },
            payload: {
              phase: "dry_run_preview",
              target: { name: "OpsSvc.create", description: "新建记录", readonly: false },
              params: { contact_phone: "***", amount: "88.00" },
              diffs: [],
            },
            interactions: [
              {
                id: "commit_1",
                label: "确认提交",
                execution: { tool: "invoke_action", params: { session_id: "s-ui-1", action: "OpsSvc.create", params: { contact_phone: "***", amount: "88.00" } } },
              },
            ],
          },
        });
      }
      if (req.name === "invoke_action") {
        return wrapToolResult({
          card: {
            schema: "oo.card/v1",
            card_id: "svc-com-ok",
            card_type: "service",
            title: "已提交",
            ontology: "generic_ops",
            session_id: "s-ui-1",
            mode: "live",
            actor: { actor_id: "op:1", role: "Operator", display_name: "张专员" },
            payload: {
              phase: "committed",
              target: { name: "OpsSvc.create", description: "新建记录", readonly: false },
              params: { contact_phone: "***", amount: "88.00" },
              diffs: [],
            },
            interactions: [],
          },
        });
      }
      return wrapToolResult({});
    },
  };
  const ctrl = createM0CardController({ root, documentRef: doc, bridge });
  ctrl.state._counterChat = { open: true, turns: [], publicRole: "Desk" };
  ctrl.state._staffQueue = { open: true, threads: [] };
  ctrl.applyToolResult(
    wrapToolResult({
      card: {
        schema: "oo.card/v1",
        card_id: "svc-form-masked",
        card_type: "service",
        title: "新建记录",
        ontology: "generic_ops",
        session_id: "s-ui-1",
        mode: "live",
        actor: { actor_id: "op:1", role: "Operator", display_name: "张专员" },
        payload: {
          phase: "form",
          target: { name: "OpsSvc.create", description: "新建记录", readonly: false },
          params: {},
          input_schema: {
            type: "object",
            properties: {
              contact_phone: { type: "string", description: "联系电话", "x-oo-masked": true },
              amount: { type: "string", format: "decimal", description: "金额" },
            },
            required: ["contact_phone", "amount"],
          },
        },
        interactions: [],
      },
    })
  );
  assert.equal(ctrl.state._counterChat.open, false, "pushCard must close CounterChat overlay");
  assert.equal(ctrl.state._staffQueue.open, false, "pushCard must close StaffQueue overlay");

  // 3. DEF-P1-10: Fill masked phone + invalid amount -> server rejects with '***' -> form keeps typed phone!
  const form1 = root.querySelector('[data-oo-form-target="OpsSvc.create"]');
  assert.ok(form1);
  const inputs1 = form1.querySelectorAll("input");
  const phoneInp1 = inputs1.find((i) => i.name === "contact_phone") || inputs1[0];
  const amtInp1 = inputs1.find((i) => i.name === "amount") || inputs1[1];
  phoneInp1.value = "13800138000";
  amtInp1.value = "0.00";
  await form1.dispatch("submit");
  await new Promise((r) => setTimeout(r, 0));

  const formRej = root.querySelector('[data-oo-form-target="OpsSvc.create"]');
  assert.ok(formRej, "Rejected card must render retry form");
  const inputsRej = formRej.querySelectorAll("input");
  const phoneInpRej = inputsRej.find((i) => i.name === "contact_phone") || inputsRej[0];
  const amtInpRej = inputsRej.find((i) => i.name === "amount") || inputsRej[1];
  assert.equal(phoneInpRej.value, "13800138000", "Typed masked phone MUST be preserved on validation failure!");

  // Fix amount and submit -> commits cleanly and clears local draft memory!
  amtInpRej.value = "88.00";
  await formRej.dispatch("submit");
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(ctrl.state._lastSubmittedFormDraft, null, "Local masked draft MUST be wiped immediately after commit");
});

test("M2 external agent lease binding form, one-time token card dismissal/refresh wipe, and Chinese labels", async () => {
  const { doc, root } = createFakeDoc();
  const calls = [];
  let bindingsList = [
    {
      binding_id: "actor::u:clerk",
      slot_kind: "role",
      slot_name: "SpecialistRole",
      slot_label: "独立评测岗位",
      bound_world_uri: "world://_local/u:clerk",
      bound_display_name: "张专员",
      bound_kind: "human",
      status: "active",
      rls_tags: {},
      a2a_endpoint: "",
      active_lease_count: 0,
    },
  ];
  let canManageFlag = true;

  const bridge = {
    canSendMessage: () => true,
    callServerTool: async ({ name, arguments: args }) => {
      calls.push({ name, args });
      if (name === "world_ops" && args.op === "list_bindings") {
        return wrapToolResult({
          world_uri: "world://qa/default",
          can_manage: canManageFlag,
          allow_loopback_a2a: true,
          available_roles: [
            { name: "SpecialistRole", label: "独立评测岗位" },
            { name: "AuditorRole", label: "独立盲区质询官" },
          ],
          count: bindingsList.length,
          bindings: bindingsList,
        });
      }
      if (name === "world_ops" && args.op === "bind_external_agent_lease") {
        const newBinding = {
          binding_id: "BND-EXT-01",
          slot_kind: "role",
          slot_name: args.role_name,
          slot_label: "独立评测岗位",
          bound_world_uri: "world://agent/antigravity-ux",
          bound_display_name: args.display_name,
          bound_kind: "agent",
          status: "active",
          rls_tags: args.rls_tags || {},
          a2a_endpoint: args.a2a_endpoint || "",
          active_lease_count: 1,
        };
        bindingsList = [...bindingsList, newBinding];
        return wrapToolResult({
          access_token: "oo_rl_ONE_TIME_SECRET_TOKEN_999",
          lease_id: "RL-EXT-01",
          binding_id: "BND-EXT-01",
          actor_id: "ext:antigravity-ux",
          role_name: args.role_name,
          role_label: "独立评测岗位",
          display_name: args.display_name,
          rls_tags: args.rls_tags || {},
          a2a_endpoint: args.a2a_endpoint || "",
          expires_at: "2027-01-01T08:00:00+00:00",
          osdk_mcp_url: "http://127.0.0.1:8765/mcp",
          osdk_base_url: "http://127.0.0.1:8765",
        });
      }
      return wrapToolResult({});
    },
  };

  const ctrl = createM0CardController({ root, documentRef: doc, bridge });
  ctrl.applyToolResult(
    wrapToolResult({
      session_id: "s-adm-bind",
      switcher_mode: "directory",
      sessions: [
        { session_id: "s-adm-bind", ontology: "qa_demo", role: "admin", role_label: "系统管理员", display_name: "管理员", mode: "live", active: true },
      ],
      card: {
        schema: "oo.card/v1",
        card_type: "role",
        title: "系统管理员",
        card_id: "role:admin:qa_demo",
        ontology: "qa_demo",
        session_id: "s-adm-bind",
        mode: "live",
        actor: { actor_id: "admin:1", role: "admin", display_name: "管理员" },
        payload: {
          role: { name: "admin", description: "系统管理员" },
          entity_labels: {},
          shortcuts: { entities: ["WorkItemGroup"], entity_counts: { WorkItemGroup: 2 } },
          inbox: { items: [], count: 0 },
        },
        interactions: [],
      },
    })
  );

  // 1. Built-in WorkItemGroup fallback label in UI nav/cards MUST render "汇合栅栏" (not raw English)
  assert.match(root.textContent, /汇合栅栏/, "WorkItemGroup must render Chinese label '汇合栅栏'");
  assert.doesNotMatch(root.textContent, /\bWorkItemGroup\b/, "Raw English WorkItemGroup must not leak to UI");

  // 2. Open bindings panel -> check human badge says "本地人工账号" (NOT "本地终端") and toggle button visible
  const openBtn = root.querySelector('[data-oo-bindings-toggle="1"]');
  assert.ok(openBtn);
  await openBtn.dispatch("click");
  await new Promise((r) => setTimeout(r, 0));

  const panel = root.querySelector('[data-oo-bindings-panel="1"]');
  assert.ok(panel);
  assert.match(panel.textContent, /本地人工账号/, "Human bound_kind badge must be '本地人工账号'");
  assert.doesNotMatch(panel.textContent, /本地终端/, "Old '本地终端' label must be replaced");

  const addToggle = root.querySelector('[data-oo-bind-agent-toggle="1"]');
  assert.ok(addToggle && addToggle.textContent.includes("绑定外部智能体"));
  await addToggle.dispatch("click");
  await new Promise((r) => setTimeout(r, 0));

  // 3. Fill bind external agent form and submit
  const form = root.querySelector('[data-oo-bind-agent-form="1"]');
  assert.ok(form, "Bind external agent form must expand on toggle click");
  const selRole = form.querySelector('[data-oo-bind-field="role_name"]');
  const inpName = form.querySelector('[data-oo-bind-field="display_name"]');
  const inpRls = form.querySelector('[data-oo-bind-field="rls_tags"]');
  const inpEp = form.querySelector('[data-oo-bind-field="a2a_endpoint"]');
  const inpTtl = form.querySelector('[data-oo-bind-field="ttl_seconds"]');

  assert.equal(selRole.children.length, 2, "Dropdown must list available internal roles");
  selRole.value = "SpecialistRole";
  inpName.value = "Antigravity 体验评委";
  inpRls.value = "perspective=ux";
  inpEp.value = "http://127.0.0.1:18890/a2a";
  inpTtl.value = "1800";

  await form.dispatch("submit");
  await new Promise((r) => setTimeout(r, 0));

  const bindCall = calls.find((c) => c.name === "world_ops" && c.args.op === "bind_external_agent_lease");
  assert.ok(bindCall, "Submitting form must invoke world_ops bind_external_agent_lease");
  assert.equal(bindCall.args.role_name, "SpecialistRole");
  assert.equal(bindCall.args.display_name, "Antigravity 体验评委");
  assert.deepEqual(bindCall.args.rls_tags, { perspective: "ux" });
  assert.equal(bindCall.args.a2a_endpoint, "http://127.0.0.1:18890/a2a");
  assert.equal(bindCall.args.ttl_seconds, 1800);

  // 4. One-time issued lease card appears with token, copy button, binding/lease IDs, MCP & REST URLs
  const leaseCard = root.querySelector('[data-oo-issued-lease-card="1"]');
  assert.ok(leaseCard, "One-time issued lease card must appear immediately after issuance");
  assert.match(leaseCard.textContent, /短期岗位租约已签发（明文令牌仅此显示一次）/);
  assert.equal(leaseCard.querySelector('[data-oo-issued-token="1"]').textContent, "oo_rl_ONE_TIME_SECRET_TOKEN_999");
  assert.ok(leaseCard.querySelector('[data-oo-copy-issued-token="1"]'), "One-click copy token button must exist");
  assert.match(leaseCard.textContent, /BND-EXT-01/);
  assert.match(leaseCard.textContent, /RL-EXT-01/);
  assert.match(leaseCard.textContent, /http:\/\/127\.0\.0\.1:8765\/mcp/);
  assert.match(leaseCard.textContent, /http:\/\/127\.0\.0\.1:8765/);

  // Existing binding card row shows A2A callback + active lease count and ZERO plaintext token
  const newRow = root.querySelector('[data-oo-binding-id="BND-EXT-01"]');
  assert.ok(newRow);
  assert.match(newRow.textContent, /A2A 回调：http:\/\/127\.0\.0\.1:18890\/a2a/);
  assert.match(newRow.textContent, /有效租约：1/);
  assert.doesNotMatch(newRow.textContent, /oo_rl_ONE_TIME_SECRET_TOKEN_999/);

  // 5. Clicking refresh MUST wipe the one-time plaintext token card permanently!
  const refreshBtn = Array.from(root.querySelectorAll("button")).find((b) => b.textContent.includes("刷新"));
  assert.ok(refreshBtn);
  await refreshBtn.dispatch("click");
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(root.querySelector('[data-oo-issued-lease-card="1"]'), null, "Refresh must clear one-time token card");
  assert.doesNotMatch(root.textContent, /oo_rl_ONE_TIME_SECRET_TOKEN_999/, "Plaintext token must never reappear after refresh");

  // 6. Read-only user (can_manage=false) MUST NOT see "+ 绑定外部智能体" button
  canManageFlag = false;
  await refreshBtn.dispatch("click");
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(root.querySelector('[data-oo-bind-agent-toggle="1"]'), null, "Non-admin read-only view must hide bind agent toggle");
});

test("M2 admin identity switch entry: hidden when disallowed, 1-click admin switch in switcher & bindings drawer", async () => {
  const { doc, root } = createFakeDoc();
  const calls = [];
  let allowAdminSwitch = false;
  let sessionsList = [
    { session_id: "s-biz-1", ontology: "qa_demo", role: "Coordinator", role_label: "验收总控", display_name: "质控总控官", mode: "live", active: true },
  ];

  const bridge = {
    canSendMessage: () => true,
    callServerTool: async ({ name, arguments: args }) => {
      calls.push({ name, args });
      if (name === "world_ops" && args.op === "identity_directory") {
        return wrapToolResult({
          switcher_mode: "directory",
          active_session_id: args.session_id,
          sessions: sessionsList,
          linked_identities: [],
          roster: { ontology: "qa_demo", world_id: "live", groups: [] },
          allow_admin_switch: allowAdminSwitch,
          admin_identity: allowAdminSwitch
            ? {
                role: "admin",
                role_label: "系统管理员",
                actor_id: "admin:workbench",
                display_name: "系统管理员（槽位与租约管理）",
                surface: "role",
                actor_type: "human",
                rls_tags: {},
              }
            : null,
        });
      }
      if (name === "world_ops" && args.op === "list_bindings") {
        const isAdm = args.session_id === "s-adm-new";
        return wrapToolResult({
          world_uri: "world://qa/default",
          can_manage: isAdm,
          can_switch_admin: !isAdm && allowAdminSwitch,
          allow_loopback_a2a: true,
          available_roles: [{ name: "Coordinator", label: "验收总控" }],
          count: 1,
          bindings: [
            {
              binding_id: "actor::coord:1",
              slot_kind: "role",
              slot_name: "Coordinator",
              slot_label: "验收总控",
              bound_world_uri: "world://_local/coord:1",
              bound_display_name: "质控总控官",
              bound_kind: "human",
              status: "active",
              rls_tags: {},
              a2a_endpoint: "",
              active_lease_count: 0,
            },
          ],
        });
      }
      if (name === "open_session" && args.role === "admin") {
        const admSess = {
          session_id: "s-adm-new",
          ontology: "qa_demo",
          role: "admin",
          role_label: "系统管理员",
          display_name: args.actor_display_name || "系统管理员（槽位与租约管理）",
          mode: "live",
          active: true,
        };
        sessionsList = [...sessionsList.filter((s) => s.session_id !== "s-adm-new"), admSess];
        return wrapToolResult({
          session_id: "s-adm-new",
          switcher_mode: "directory",
          sessions: sessionsList,
          card: {
            schema: "oo.card/v1",
            card_type: "role",
            title: "系统管理员",
            card_id: "role:admin:qa_demo",
            ontology: "qa_demo",
            session_id: "s-adm-new",
            mode: "live",
            actor: { actor_id: "admin:workbench", role: "admin", display_name: "系统管理员（槽位与租约管理）" },
            payload: { role: { name: "admin", description: "系统管理员" }, shortcuts: { entities: [] }, inbox: { items: [], count: 0 } },
            interactions: [],
          },
        });
      }
      if (name === "list_active_sessions") {
        return wrapToolResult({ switcher_mode: "directory", sessions: sessionsList });
      }
      return wrapToolResult({});
    },
  };

  const ctrl = createM0CardController({ root, documentRef: doc, bridge });
  ctrl.applyToolResult(
    wrapToolResult({
      session_id: "s-biz-1",
      switcher_mode: "directory",
      sessions: sessionsList,
      card: {
        schema: "oo.card/v1",
        card_type: "role",
        title: "验收总控",
        card_id: "role:Coordinator:qa_demo",
        ontology: "qa_demo",
        session_id: "s-biz-1",
        mode: "live",
        actor: { actor_id: "coord:1", role: "Coordinator", display_name: "质控总控官" },
        payload: { role: { name: "Coordinator", description: "验收总控" }, shortcuts: { entities: [] }, inbox: { items: [], count: 0 } },
        interactions: [],
      },
    })
  );

  // 1. When allow_admin_switch=false -> switcher hides admin section & bindings hides shortcut
  const swToggle = root.querySelector('[data-oo-switcher-toggle="1"]');
  await swToggle.dispatch("click");
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(root.querySelector('[data-oo-switcher-admin-section="1"]'), null, "Admin section must stay hidden when allow_admin_switch=false");

  const bindToggle = root.querySelector('[data-oo-bindings-toggle="1"]');
  await bindToggle.dispatch("click");
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(root.querySelector('[data-oo-switch-admin-bindings="1"]'), null, "Switch-to-admin button must stay hidden when can_switch_admin=false");

  // 2. When allow_admin_switch=true -> switcher shows 🛡 系统管理 & bindings drawer shows 🛡 切至系统管理员操作
  allowAdminSwitch = true;
  await swToggle.dispatch("click"); // close
  await swToggle.dispatch("click"); // reopen & reload identity_directory
  await new Promise((r) => setTimeout(r, 0));
  const admSec = root.querySelector('[data-oo-switcher-admin-section="1"]');
  assert.ok(admSec && admSec.textContent.includes("系统管理"));
  assert.ok(root.querySelector('[data-oo-switcher-admin-entry="1"]').textContent.includes("系统管理员（槽位与租约管理）"));

  // Refresh bindings panel while still non-admin -> shortcut button appears
  const refBtn = Array.from(root.querySelectorAll("button")).find((b) => b.textContent.includes("刷新"));
  await refBtn.dispatch("click");
  await new Promise((r) => setTimeout(r, 0));
  const swAdmBtn = root.querySelector('[data-oo-switch-admin-bindings="1"]');
  assert.ok(swAdmBtn && swAdmBtn.textContent.includes("切至系统管理员操作"));

  // 3. Clicking 🛡 切至系统管理员操作 opens role='admin', keeps bindings panel open, and immediately unlocks + 绑定外部智能体!
  await swAdmBtn.dispatch("click");
  await new Promise((r) => setTimeout(r, 0));
  const openAdmCall = calls.find((c) => c.name === "open_session" && c.args.role === "admin");
  assert.ok(openAdmCall && openAdmCall.args.actor_id === "admin:workbench" && openAdmCall.args.peer_session_id === "s-biz-1");
  assert.ok(root.querySelector('[data-oo-bindings-panel="1"]'), "Bindings drawer must stay open after switching to admin");
  assert.ok(root.querySelector('[data-oo-bind-agent-toggle="1"]'), "+ 绑定外部智能体 button must appear immediately after switching to admin");
  assert.equal(root.querySelector('[data-oo-switch-admin-bindings="1"]'), null, "Switch-to-admin button must vanish once already admin");
});

test("DEF-001 ratchet: instantiate tab preserves selected ontology Chinese labels across filter changes and allows chip removal", async () => {
  const { doc, root } = createFakeDoc();
  const catalog = [
    {
      ontology_id: "workspace:alpha_suite",
      name: "alpha_suite",
      label: "甲乙协同总装平台",
      source: "workspace",
      layer: "workspace",
      category: "enterprise",
      description: "综合业务蓝图",
      entity_count: 10,
      role_count: 6,
      has_runtime: true,
    },
    {
      ontology_id: "workspace:beta_shop",
      name: "beta_shop",
      label: "乙类门店收银系统",
      source: "workspace",
      layer: "workspace",
      category: "enterprise",
      description: "门店收银与排班",
      entity_count: 5,
      role_count: 2,
      has_runtime: true,
    },
  ];
  const bridge = {
    canSendMessage: () => false,
    async callServerTool(req) {
      if (req.name === "world_ops" && req.arguments.op === "list_ontology_registry") {
        const q = String(req.arguments.query || "");
        const filtered = q ? catalog.filter((e) => e.label.includes(q) || e.description.includes(q)) : catalog;
        return wrapToolResult({ count: filtered.length, entries: filtered });
      }
      return wrapToolResult({ ok: true });
    },
  };

  const ctrl = createM0CardController({ root, doc, bridge });
  ctrl.applyToolResult(
    wrapToolResult({
      switcher_mode: "directory",
      sessions: [],
      society: {
        society_id: "default",
        name: "默认虚拟社会",
        individual_hosts: [],
        individuals: [],
        enterprises: [],
        institutions: [],
        bindings: [],
        revocations: [],
        counts: { individuals: 0, individual_hosts: 0, enterprises: 0, institutions: 0, active_bindings: 0 },
      },
    })
  );

  await root.querySelector('[data-oo-society-cta="instantiate"]').dispatch("click");
  // Check the first ontology ("甲乙协同总装平台")
  const cbs = root.querySelectorAll(".oo-soc-checkbox");
  assert.equal(cbs.length, 2);
  cbs[0].checked = true;
  await cbs[0].dispatch("change");
  assert.match(root.querySelector('[data-oo-selected-summary="1"]').textContent, /甲乙协同总装平台/);

  // Now search so the selected ontology disappears from Step 1
  const searchInp = root.querySelector('[data-oo-registry-search="1"]');
  searchInp.value = "门店";
  await searchInp.dispatch("input");
  const searchBtn = Array.from(root.querySelectorAll("button")).find((b) => b.textContent.trim() === "搜索");
  await searchBtn.dispatch("click");

  // Step 1 shows only the filtered ontology, while Step 2 MUST still show the Chinese label (NOT workspace:alpha_suite!)
  assert.equal(root.querySelectorAll(".oo-soc-checkbox").length, 1);
  const selBar = root.querySelector('[data-oo-selected-summary="1"]');
  assert.ok(selBar.textContent.includes("甲乙协同总装平台"), "Selected ontology Chinese label must persist after filtering");
  assert.ok(!selBar.textContent.includes("workspace:alpha_suite"), "Raw ontology_id must NOT replace cached Chinese label");

  // Step 2 instance name field carries the wide layout modifier class
  const nameInp = root.querySelector('[data-oo-inst-display-name="1"]');
  assert.ok(nameInp.parentNode.className.includes("oo-soc-field-wide"), "Display name field must use wide layout class");

  // Removable chip unselects the off-filter ontology cleanly
  const rmBtn = root.querySelector('[data-oo-selected-remove="workspace:alpha_suite"]');
  assert.ok(rmBtn);
  await rmBtn.dispatch("click");
  assert.match(root.querySelector('[data-oo-selected-summary="1"]').textContent, /尚未勾选本体论/);
});

test("DEF-002 ratchet: world cards collapse long role lists, audit tab shows resolved names/slots, and non-monetary flows label event type", async () => {
  const { doc, root } = createFakeDoc();
  const bridge = {
    canSendMessage: () => false,
    async callServerTool() {
      return wrapToolResult({
        society: {
          society_id: "default",
          name: "默认虚拟社会",
          individual_hosts: [],
          individuals: [],
          enterprises: [
            {
              instance_id: "big_corp",
              display_name: "宏远集团",
              ontology_name: "big_onto",
              world_uri: "world://big_onto/big_corp",
              roles: Array.from({ length: 12 }, (_, i) => ({ name: `R${i}`, label: `岗位${i + 1}` })),
            },
            {
              instance_id: "small_shop",
              display_name: "微光小店",
              ontology_name: "small_onto",
              world_uri: "world://small_onto/small_shop",
              roles: [{ name: "Clerk", label: "店员" }],
            },
          ],
          institutions: [],
          bindings: [
            {
              binding_id: "BND-1",
              direction: "inward",
              host_world_uri: "world://small_onto/small_shop",
              host_display_name: "微光小店",
              host_registered: true,
              bound_world_uri: "world://person_pool/p_1",
              bound_display_name: "林晚",
              bound_registered: true,
              slot_name: "ClerkRole",
              slot_label: "门店店员",
              status: "active",
            },
          ],
          revocations: [
            {
              revocation_id: "REV-1",
              host_world_uri: "world://gone_onto/world_dead1234",
              host_display_name: "",
              host_registered: false,
              bound_world_uri: "world://person_pool/p_1",
              bound_display_name: "林晚",
              bound_registered: true,
              slot_name: "ClerkRole",
              slot_label: "门店店员",
              revoked_by: "world://gone_onto/world_dead1234",
              revoked_by_display_name: "",
              reason: "注销世界",
              revoked_at: "2026-12-31T10:15:20+00:00",
            },
          ],
          clearing_flows: [
            {
              message_id: "MSG-CLR",
              flow_kind: "clearing",
              from_world_uri: "world://big_onto/big_corp",
              to_world_uri: "world://small_onto/small_shop",
              payer_display_name: "宏远集团",
              payee_display_name: "微光小店",
              operation: "settle",
              status: "delivered",
              amount: "88.00",
              updated_at: "2026-12-31T10:00:00+00:00",
            },
            {
              message_id: "MSG-COL",
              flow_kind: "collaboration",
              from_world_uri: "world://small_onto/small_shop",
              to_world_uri: "world://person_pool/citizens",
              from_display_name: "微光小店",
              to_display_name: "市民登记台",
              interface_name: "DirectoryPort",
              operation: "lookup_member",
              status: "delivered",
              amount: "",
              updated_at: "2026-12-31T10:01:00+00:00",
            },
          ],
          counts: { individuals: 0, individual_hosts: 0, enterprises: 2, institutions: 0, active_bindings: 1 },
        },
      });
    },
  };

  const ctrl = createM0CardController({ root, doc, bridge });
  ctrl.applyToolResult(
    wrapToolResult({
      switcher_mode: "directory",
      sessions: [],
      society: {
        society_id: "default",
        name: "默认虚拟社会",
        individual_hosts: [],
        individuals: [],
        enterprises: [
          {
            instance_id: "big_corp",
            display_name: "宏远集团",
            ontology_name: "big_onto",
            world_uri: "world://big_onto/big_corp",
            roles: Array.from({ length: 12 }, (_, i) => ({ name: `R${i}`, label: `岗位${i + 1}` })),
          },
          {
            instance_id: "small_shop",
            display_name: "微光小店",
            ontology_name: "small_onto",
            world_uri: "world://small_onto/small_shop",
            roles: [{ name: "Clerk", label: "店员" }],
          },
        ],
        institutions: [],
        bindings: [],
        revocations: [],
        clearing_flows: [
          {
            message_id: "MSG-CLR",
            flow_kind: "clearing",
            payer_display_name: "宏远集团",
            payee_display_name: "微光小店",
            operation: "settle",
            status: "delivered",
            amount: "88.00",
            updated_at: "2026-12-31T10:00:00+00:00",
          },
          {
            message_id: "MSG-COL",
            flow_kind: "collaboration",
            from_display_name: "微光小店",
            to_display_name: "市民登记台",
            interface_name: "DirectoryPort",
            operation: "lookup_member",
            status: "delivered",
            amount: "",
            updated_at: "2026-12-31T10:01:00+00:00",
          },
        ],
        counts: { individuals: 0, individual_hosts: 0, enterprises: 2, institutions: 0, active_bindings: 1 },
      },
    })
  );

  // 1. Long role list collapses behind <details>, short role list renders compactly
  const bigCollapse = root.querySelector('[data-oo-roles-collapse="big_corp"]');
  assert.ok(bigCollapse && bigCollapse.textContent.includes("岗位（共 12 个）") && bigCollapse.textContent.includes("展开全部"));
  assert.equal(root.querySelector('[data-oo-roles-collapse="small_shop"]'), null);

  // 2. Non-monetary collaboration flow distinguishes itself clearly from monetary clearing
  const clrRow = root.querySelector('[data-oo-clearing-flow="MSG-CLR"]');
  const colRow = root.querySelector('[data-oo-clearing-flow="MSG-COL"]');
  assert.ok(clrRow.textContent.includes("资金清算") && clrRow.textContent.includes("¥88.00") && clrRow.textContent.includes("已清算"));
  assert.ok(
    colRow.textContent.includes("业务协同") &&
      colRow.textContent.includes("事件类型：信息查询（非资金流水）") &&
      colRow.textContent.includes("无金额 · 协同") &&
      colRow.textContent.includes("已送达")
  );

  // 3. Audit tab renders resolved Chinese names & slot labels instead of raw world:// URIs / slot IDs
  await root.querySelector('[data-oo-society-tab="audit"]').dispatch("click");
  const auditTxt = root.textContent;
  assert.ok(auditTxt.includes("林晚 → 微光小店"), "Binding must show resolved host display name");
  assert.ok(auditTxt.includes("岗位：门店店员"), "Binding must show resolved slot label");
  assert.ok(auditTxt.includes("林晚 ✕ 已注销主体（gone_onto · world_dead1234）（门店店员）"), "Deleted host must render readable label without raw world://");
  assert.ok(auditTxt.includes("2026-12-31 10:15:20"), "Revocation timestamp must be human-formatted");
  assert.ok(!auditTxt.includes("world://small_onto/small_shop"), "Raw active world URI must not leak in visible audit text");
  assert.ok(!auditTxt.includes("ClerkRole"), "Raw slot name must not leak when Chinese slot label exists");
});

test("RFC-0014 enterprise dual-memory drawer: 3 tabs, stale badge, read_memory_doc, search_episode_cases, and role permissions", async () => {
  const { doc, root } = createFakeDoc();
  const toolCalls = [];
  const bridge = {
    canSendMessage: () => false,
    async callServerTool(req) {
      toolCalls.push(req);
      if (req.name === "world_ops" && req.arguments.op === "read_memory_doc") {
        return wrapToolResult({
          ok: true,
          doc: {
            doc_id: "DOC-001",
            slug: "ops-constitution",
            version: 2,
            title: "企业运营宪法",
            summary: "核心红线摘要",
            content_md: "# 正文\n绝不绕过审批规则。",
            status: "PUBLISHED",
          },
        });
      }
      if (req.name === "world_ops" && req.arguments.op === "search_episode_cases") {
        return wrapToolResult({
          ok: true,
          count: 1,
          cases: [
            {
              case_id: "CASE-001",
              title: "未经复核放宽白名单踩坑",
              outcome_kind: "ANTI_PATTERN",
              context_summary: "修改既有测试断言",
              decision_rationale: "需由审计岗核准",
              lesson_learned: "修改既有断言必须书面申报",
            },
          ],
        });
      }
      if (req.name === "world_ops" && req.arguments.op === "list_memory_docs") {
        return wrapToolResult({ ok: true, count: 1, docs: [] });
      }
      return wrapToolResult({ ok: true });
    },
  };

  const ctrl = createM0CardController({ root, doc, bridge });
  ctrl.applyToolResult(
    wrapToolResult({
      sessions: [{ session_id: "s_mem", ontology_name: "demo", role: "Steward", surface: "role", mode: "live" }],
      card: {
        schema: "oo.card/v1",
        card_id: "c_mem_1",
        card_type: "role",
        session_id: "s_mem",
        ontology: "demo",
        ontology_label: "企业协同演示",
        mode: "live",
        title: "合规主管 · 上岗工作台",
        actor: { actor_id: "st:1", role: "Steward", display_name: "合规主管", rls_tags: {} },
        payload: {
          role: {
            name: "Steward",
            display_name: "合规主管",
            sops: [{ name: "s1", trigger: "办理审批时", instructions: "严格核对原件" }],
            institutional_memory: {
              mandatory_docs: [
                {
                  doc_id: "DOC-001",
                  slug: "ops-constitution",
                  version: 2,
                  title: "企业运营宪法",
                  doc_kind: "policy",
                  governance_tier: "L2_CONSTITUTIONAL",
                  summary: "核心红线摘要",
                  stale_warning: true,
                },
              ],
              available_docs_index: [
                {
                  doc_id: "DOC-001",
                  slug: "ops-constitution",
                  version: 2,
                  title: "企业运营宪法",
                  doc_kind: "policy",
                  summary: "核心红线摘要",
                  stale_warning: true,
                },
              ],
              caution_cases: [
                {
                  case_id: "CASE-001",
                  title: "未经复核放宽白名单踩坑",
                  outcome_kind: "ANTI_PATTERN",
                  lesson_learned: "修改既有断言必须书面申报",
                },
              ],
              stale_doc_count: 1,
              permissions: { can_create_doc_draft: true, can_publish_doc: true },
            },
          },
          dashboard: { world_display_name: "企业协同演示", nav_groups: [], active_queues: [], kpis: [] },
          shortcuts: { entities: [], entity_labels: {}, write_ops: [], readonly_ops: [] },
        },
      },
    })
  );

  // Open ? 岗位指引 drawer
  const sopBtn = root.querySelector('[data-oo-sop-toggle="1"]');
  assert.ok(sopBtn, "? 岗位指引 toggle button must render");
  await sopBtn.dispatch("click");

  const drawer = root.querySelector('[data-oo-sop-drawer="1"]');
  assert.ok(drawer, "Memory-enriched SOP drawer must open");
  assert.ok(drawer.textContent.includes("严格核对原件"), "Static @sop must render in Tab 1");
  assert.ok(drawer.textContent.includes("企业运营宪法") && drawer.textContent.includes("待复核") && drawer.textContent.includes("宪法级"));
  assert.ok(drawer.textContent.includes("未经复核放宽白名单踩坑"), "Caution ANTI_PATTERN case must render in Tab 1");

  // Click 阅读全文 -> invokes world_ops(op="read_memory_doc") and renders full Markdown safely
  await root.querySelector('[data-oo-mem-read-doc="ops-constitution"]').dispatch("click");
  assert.ok(toolCalls.some((c) => c.name === "world_ops" && c.arguments.op === "read_memory_doc"));
  assert.ok(root.textContent.includes("绝不绕过审批规则"), "Full Markdown content must render in reader");
  assert.ok(root.querySelector('[data-oo-mem-new-doc-btn="1"]'), "Authorized steward must see + 起草规范 button");

  // Switch to 历史判例 tab -> invokes world_ops(op="search_episode_cases")
  await root.querySelector('[data-oo-mem-tab="cases"]').dispatch("click");
  assert.ok(toolCalls.some((c) => c.name === "world_ops" && c.arguments.op === "search_episode_cases"));
  assert.ok(root.textContent.includes("修改既有断言必须书面申报"));
});

test("DEF-006/DEF-008: sync double-submit locks, mutually exclusive banners, tab banner cleanup, explicit instance_id validation & search race guard", async () => {
  const { doc, root } = createFakeDoc();
  const deferreds = [];
  const calls = [];
  const bridge = {
    callServerTool: (req) => {
      calls.push(req);
      const op = req.arguments && req.arguments.op;
      if (op === "list_ontology_registry") {
        return new Promise((resolve) => {
          deferreds.push({ query: req.arguments.query || "", resolve });
        });
      }
      if (op === "instantiate_world") {
        return new Promise((resolve) => {
          deferreds.push({ op, resolve });
        });
      }
      if (op === "delete_society_world") {
        return new Promise((resolve) => {
          deferreds.push({ op, resolve });
        });
      }
      if (op === "society_overview") {
        return Promise.resolve(
          wrapToolResult({
            society: {
              society_id: "default",
              name: "测试虚拟社会",
              individual_hosts: [],
              individuals: [],
              enterprises: [
                { instance_id: "dup_world", display_name: "待删除门店", ontology_name: "demo", world_uri: "world://demo/dup_world" },
              ],
              institutions: [],
              bindings: [],
              revocations: [],
              counts: { individuals: 0, individual_hosts: 0, enterprises: 1, institutions: 0, active_bindings: 0 },
            },
          })
        );
      }
      return Promise.resolve(wrapToolResult({ ok: true }));
    },
    canSendMessage: () => false,
  };

  const ctrl = createM0CardController({ root, doc, bridge });
  ctrl.applyToolResult(
    wrapToolResult({
      switcher_mode: "directory",
      sessions: [],
      society: {
        society_id: "default",
        name: "测试虚拟社会",
        individual_hosts: [],
        individuals: [],
        enterprises: [
          { instance_id: "dup_world", display_name: "待删除门店", ontology_name: "demo", world_uri: "world://demo/dup_world" },
        ],
        institutions: [],
        bindings: [],
        revocations: [],
        counts: { individuals: 0, individual_hosts: 0, enterprises: 1, institutions: 0, active_bindings: 0 },
      },
    })
  );

  // 1. Delete double/triple-click lock: only 1 delete_society_world RPC fires & button disables synchronously
  await root.querySelector('[data-oo-delete-world="dup_world"]').dispatch("click");
  const okDelBtn = root.querySelector('[data-oo-delete-confirm="dup_world"]');
  const pDel1 = okDelBtn.dispatch("click");
  assert.equal(okDelBtn.disabled, true, "Delete confirm button MUST disable synchronously on first click");
  const pDel2 = okDelBtn.dispatch("click");
  const delCalls = calls.filter((c) => c.arguments && c.arguments.op === "delete_society_world");
  assert.equal(delCalls.length, 1, "Rapid double-click on confirm delete MUST send only 1 RPC");
  deferreds.shift().resolve(
    wrapToolResult({
      deleted: { instance_id: "dup_world", display_name: "待删除门店", revoked_count: 0 },
      society: {
        society_id: "default",
        name: "测试虚拟社会",
        individual_hosts: [],
        individuals: [],
        enterprises: [],
        institutions: [],
        bindings: [],
        revocations: [],
        counts: { individuals: 0, individual_hosts: 0, enterprises: 0, institutions: 0, active_bindings: 0 },
      },
    })
  );
  await Promise.all([pDel1, pDel2]);
  assert.match(root.textContent, /已永久删除「待删除门店」/);

  // 2. Switching tab MUST clear historical green delete banner
  const tabInst = root.querySelector('[data-oo-society-tab="instantiate"]');
  const pTab = tabInst.dispatch("click");
  assert.doesNotMatch(root.textContent, /已永久删除「待删除门店」/, "Historical delete notice MUST clear on tab switch");

  // 3. DEF-008 async registry search race: stale slow '<script>' returning 0 MUST NOT overwrite newer fast '园区设施报修' returning 1!
  deferreds.shift().resolve(
    wrapToolResult({
      entries: [{ ontology_id: "workspace:facility", name: "facility", label: "园区设施报修", source: "workspace", category: "enterprise" }],
    })
  );
  await pTab;
  const searchInp = root.querySelector('[data-oo-registry-search="1"]');
  const searchBtn = root.querySelectorAll("button").find((b) => b.textContent === "搜索");
  searchInp.value = "<script>alert(1)</script>";
  await searchInp.dispatch("input");
  const pRaceSlow = searchBtn.dispatch("click");
  searchInp.value = "园区设施报修";
  await searchInp.dispatch("input");
  const pRaceFast = searchBtn.dispatch("click");
  const slowDef = deferreds.find((d) => d.query === "<script>alert(1)</script>");
  const fastDef = deferreds.find((d) => d.query === "园区设施报修");
  fastDef.resolve(
    wrapToolResult({
      entries: [{ ontology_id: "workspace:facility", name: "facility", label: "园区设施报修", source: "workspace", category: "enterprise" }],
    })
  );
  await pRaceFast;
  slowDef.resolve(wrapToolResult({ entries: [] }));
  await pRaceSlow;
  assert.match(root.textContent, /共找到 1 个/);
  assert.doesNotMatch(root.textContent, /共找到 0 个/);

  // 4. DEF-008 explicit instance_id client-side rejection (zero RPC sent)
  const cb = root.querySelector('[data-oo-registry-item="workspace:facility"]').querySelector("input");
  cb.checked = true;
  await cb.dispatch("change");
  const idInp = root.querySelector('[data-oo-inst-id="1"]');
  idInp.value = "../bad id!";
  await idInp.dispatch("input");
  await root.querySelector('[data-oo-inst-submit="1"]').dispatch("click");
  assert.equal(calls.filter((c) => c.arguments && c.arguments.op === "instantiate_world").length, 0, "Invalid instance_id MUST be rejected before RPC");
  assert.match(root.textContent, /格式不合法/);

  // 5. DEF-006 instantiate double-click lock & mutually exclusive red/green banners
  idInp.value = "good_id_1";
  await idInp.dispatch("input");
  const subBtn = root.querySelector('[data-oo-inst-submit="1"]');
  const pInst1 = subBtn.dispatch("click");
  assert.equal(subBtn.disabled, true, "Instantiate button MUST disable synchronously on first click");
  const pInst2 = subBtn.dispatch("click");
  assert.equal(calls.filter((c) => c.arguments && c.arguments.op === "instantiate_world").length, 1, "Rapid double-click on instantiate MUST send only 1 RPC");
  const instDef = deferreds.find((d) => d.op === "instantiate_world");
  instDef.resolve({
    isError: true,
    structuredContent: { ok: false, error: "WORLD_INSTANCE_ALREADY_EXISTS", message: "虚拟社会中已存在编号为「good_id_1」的世界实例" },
    content: [],
  });
  await Promise.all([pInst1, pInst2]);
  assert.equal(root.querySelectorAll(".oo-status-err").length, 1);
  assert.equal(root.querySelectorAll(".oo-status-ok").length, 0, "Error and success banners MUST NEVER coexist");
});

test("DEF-006 & DEF-009: counter chat disables send synchronously against triple-click & hides society/mode controls for public visitor", async () => {
  const { doc, root } = createFakeDoc();
  let sendCalls = 0;
  let releaseSend = null;
  const bridge = {
    callServerTool: (req) => {
      const op = req.arguments && req.arguments.op;
      if (op === "counter_open_thread") {
        return Promise.resolve(
          wrapToolResult({
            target_display_name: "测试门店",
            thread: { thread_id: "CHAT-1", public_role: "DeskRole", public_role_label: "接待柜台", handler_mode: "ai", status: "OPEN" },
            turns: [],
          })
        );
      }
      if (op === "counter_send_message") {
        sendCalls += 1;
        return new Promise((resolve) => {
          releaseSend = resolve;
        });
      }
      return Promise.resolve(wrapToolResult({ ok: true }));
    },
    canSendMessage: () => false,
  };

  const ctrl = createM0CardController({ root, doc, bridge });
  ctrl.applyToolResult(
    wrapToolResult({
      switcher_mode: "directory",
      sessions: [{ session_id: "s_pub", ontology: "demo", role: "__public__", surface: "public", actor_id: "guest:1", display_name: "公众访客", mode: "live" }],
      society: { society_id: "default", name: "默认虚拟社会", individual_hosts: [], individuals: [], enterprises: [], institutions: [], bindings: [], revocations: [] },
      card: {
        schema: "oo.card/v1",
        card_type: "role",
        card_id: "c_pub",
        ontology: "demo",
        session_id: "s_pub",
        mode: "live",
        actor: { actor_id: "guest:1", role: "__public__", display_name: "公众访客" },
        payload: {
          role: {
            name: "公开服务台",
            public: true,
            world_display_name: "测试门店",
            public_roles: [{ name: "DeskRole", label: "接待柜台", handler_mode: "ai" }],
          },
          inbox: { items: [] },
          shortcuts: { entities: [], write_ops: [], readonly_ops: [] },
        },
        interactions: [],
      },
    })
  );
  assert.equal(ctrl.state.societyOverview, null, "Applying public card MUST clear cached societyOverview (DEF-009)");
  assert.equal(root.querySelector('[data-oo-society-toggle="1"]'), null);

  await root.querySelector('[data-oo-portal-chat="DeskRole"]').dispatch("click");
  assert.equal(root.querySelector('[data-oo-society-toggle="1"]'), null, "Counter chat opened from public portal MUST NOT expose 🌐 虚拟社会 (DEF-009)");
  assert.equal(root.querySelector('[data-oo-counter-mode-toggle]'), null, "Public visitor MUST NOT see AI/human mode toggle");

  const inp = root.querySelector('[data-oo-counter-input="1"]');
  const sendBtn = root.querySelector('[data-oo-counter-send="1"]');
  inp.value = "一杯美式";
  await inp.dispatch("input");
  const p1 = sendBtn.dispatch("click");
  assert.equal(sendBtn.disabled, true, "Send button MUST disable synchronously on first click");
  assert.equal(inp.disabled, true, "Chat input MUST disable synchronously on first click");
  const p2 = sendBtn.dispatch("click");
  const p3 = sendBtn.dispatch("click");
  assert.equal(sendCalls, 1, "Triple-clicking Send MUST dispatch only 1 counter_send_message RPC");
  releaseSend(
    wrapToolResult({
      thread: { thread_id: "CHAT-1", public_role: "DeskRole", public_role_label: "接待柜台", handler_mode: "ai", status: "OPEN" },
      turns: [{ turn_id: "T1", sender_side: "caller", sender_display_name: "访客", text: "一杯美式", receipts: [] }],
    })
  );
  await Promise.all([p1, p2, p3]);
  assert.equal(sendCalls, 1);
});
