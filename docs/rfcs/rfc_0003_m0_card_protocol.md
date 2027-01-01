# RFC-0003: M0 运行态 DSH 符号主义三卡片 JSON 协议（`oo.card/v1`）

- **状态**: Accepted（已审定落地：实现 `openontology/mcp/cards.py`、`oo-m0` 确定性附带 `"card"` 与 DSH 渲染插件 `dsh-openontology-m0`）
- **适用范围**: **仅面向 M0 业务运行态**（`/oo-run` 替代传统 ERP/CRM 界面），由 `openontology/mcp/`（Layer 1）确定性产出，由 DSH 卡片插件（Layer 3）纯只读/表单投影渲染
- **依赖规范**: [RFC-0002（v4 极简元模型）](rfc_0002_v4_clean_metamodel.md)、[architecture.md](../architecture.md)

---

## 1. 设计原则与边界红线

### 1.1 为什么只需要 3 张卡片？
在 M0 业务运行态中，区分两类 `Role` 承担者：
- **AI 自主运行的 `Role`（`RoleRunner`）**：直接消费 `OSDK` / MCP，**不需要 UI 卡片**。
- **人类上岗扮演的 `Role`**（如库房管理员、门店店长、财务审核员）：用自然语言与 Agent 协作，但纯对话难以精确呈现高密度符号主义信息（待办队列、对象表格、FSM 状态轨、脱敏标识、写操作 Diff）。

用 **3 张正交 DSH 卡片** 完整替代传统 ERP/CRM 的三大界面形态：

| 卡片 `card_type` | 适用对象 | 替代传统 UI | 确定性数据来源（`oo-m0` MCP） |
| :--- | :--- | :--- | :--- |
| **`role`** | 人类上岗 `Role` 工作台 | 首页工作台 + 待办中心 | `open_session` / `get_role_handbook` + `work_items(op="inbox")` |
| **`entity`** | 业务对象（含单条 `WorkItem`） | 详情页 + 列表页 + 汇总 KPI | `query_objects` / `work_items(op="get")` |
| **`service`** | 确定性操作（覆盖 `Service.@op` 与 `Entity.@action`） | 只读报表 + 表单弹窗 + 提交 Diff 确认 | `call_readonly_service` / `dry_run_action` / `invoke_action` |

### 1.2 三条不可妥协的工程红线
1. **零 LLM 编造（Deterministic-Only Payload）**：卡片 JSON 必须由 Layer 1 `oo-m0` Worker 确定性构造，LLM 只负责自然语言解说与流程编排，**严禁由 LLM 手拼或改写**金额、状态、脱敏值、`diff` 或回流参数。
2. **安全膜 100% 穿透（Zero Side-Channel / Zero Escalation）**：卡片内所有对象行已由 OSDK 下推 RLS；所有 `__masked_fields__` 在 Worker 侧已替换为 `"***"` 并打标 `masked: true`；`sandbox` 模式卡片必须在信封层显式标注 `mode: "sandbox"`（渲染端必须加显著沙盘水印，防止人类误当真库落账）。
3. **交互不绕过 OSDK（OSDK-Only Callback）**：卡片上的按钮（接单、确认提交、同意/驳回）只能触发受控的 `oo-m0` MCP 调用，**绝不直连数据库、绝不绕过 `Actor` 权限校验**；从 `dry_run_preview` 点击“确认提交”时必须校验 `params_hash`，保证预览与落盘参数 100% 一致。
4. **内外可见性红线（Gate 4 & Gate 6）**：本协议的 3 张 M0 卡片（尤其是 `entity` 详情与 `service` 字段级 `diffs`）**仅面向内部上岗人类与内部 Debug**；外部人员与柜台 `public Role` 交互时只能经 `RuntimeGateway` 看到自然语言与纯 `Value` 回执，严禁向外部人员暴露内部 `Entity` 结构或内部 `diffs`。
5. **M0 多 `Role` 隔离纪律**：当内部 AI `Role` 作为 DSH Agent Team 成员运行时，必须与研发态 `/oo-team` 物理隔离、通过受限 Preset（`tools.restrict`）与 `OO_M0_LOCKED_ACTOR` 锁定仅操作本体论工具；业务交接以 `WorkItem` 为唯一真源，队友私聊仅作唤醒或 Debug 解释。

---

## 2. 统一信封协议（`CardEnvelope` · `oo.card/v1`）

所有 3 张卡片共享同一外层信封结构：

```json
{
  "schema": "oo.card/v1",
  "card_type": "role | entity | service",
  "card_id": "card_9f3c1a2b",
  "ontology": "retail_o2c",
  "session_id": "m0_abc123",
  "mode": "live | sandbox",
  "clock_now": "2026-12-16T23:45:00+08:00",
  "actor": {
    "actor_id": "human:zhang_wei",
    "role": "WarehouseManager",
    "rls_tags": { "warehouse": "SH-01" }
  },
  "title": "库房管理员工作台",
  "subtitle": "retail_o2c · warehouse=SH-01",
  "payload": {},
  "interactions": []
}
```

### 2.1 受控交互回流结构（`CardActionIntent`）

卡片中任意可点击按钮（顶部、行内或底部确认栏）统一使用 `CardActionIntent`：

```json
{
  "id": "confirm_ship_so102",
  "label": "确认出库提交",
  "style": "primary | secondary | danger",
  "execution": {
    "tool": "invoke_action",
    "params": {
      "session_id": "m0_abc123",
      "action": "WarehouseService.ship_order",
      "params": { "order_id": "SO-102", "qty": 10 }
    },
    "params_hash": "sha256:4b8e2f..."
  },
  "fallback_prompt": "确认执行 WarehouseService.ship_order(order_id='SO-102', qty=10)",
  "requires_confirm": false
}
```

- **直连宿主模式（推荐）**：DSH 渲染端直接按 `execution.tool` + `execution.params` 回调 `oo-m0` MCP（零 LLM 中转，零幻觉）。
- **对话回退模式**：若宿主暂不支持直接回调 MCP，则点击按钮将 `fallback_prompt` 发送为一条用户确认消息，由 `/oo-run` 代理执行。

---

## 3. 三张卡片精确 Payload 规范

### 3.1 Card 1：`role`（人类上岗工作台卡）

- **何时产出**：`open_session`、`get_role_handbook`、`work_items(op="inbox")`
- **核心价值**：人类上岗后一眼看清“我是谁、我的隔离范围、待我处理的 `WorkItem` 收件箱、我能做哪些业务操作”。

```json
{
  "schema": "oo.card/v1",
  "card_type": "role",
  "card_id": "card_role_01",
  "ontology": "warehouse_ops",
  "session_id": "m0_wh01",
  "mode": "live",
  "clock_now": "2026-12-16T23:45:00+08:00",
  "actor": {
    "actor_id": "human:wang_lei",
    "role": "WarehouseManager",
    "rls_tags": { "warehouse": "SH-01" }
  },
  "title": "WarehouseManager · 上岗工作台",
  "subtitle": "上海一号仓（LIVE）",
  "payload": {
    "role": {
      "name": "WarehouseManager",
      "description": "负责本仓区库存核验、出库复核与异常盘点处理。",
      "public": false,
      "can_delegate_to": ["FinanceAuditor", "LogisticsService"],
      "sops": [
        {
          "name": "ship_confirmed_order",
          "trigger": "收到待出库 WorkItem",
          "instructions": "先核验可用库存，再执行出库并完成 WorkItem。"
        }
      ]
    },
    "inbox": {
      "open_count": 2,
      "in_progress_count": 1,
      "items": [
        {
          "item_id": "WI-SHIP-102",
          "from_role": "SalesDesk",
          "operation": "ship_order",
          "summary": "订单 SO-102 申请上海一号仓出库 10 件 SKU-A",
          "status": "OPEN",
          "created_at": "2026-12-16T22:10:00+08:00",
          "payload": { "order_id": "SO-102", "sku": "SKU-A", "qty": 10 },
          "actions": [
            {
              "id": "open_wi_102",
              "label": "查看详情",
              "style": "secondary",
              "execution": {
                "tool": "work_items",
                "params": { "session_id": "m0_wh01", "op": "get", "item_id": "WI-SHIP-102" }
              },
              "fallback_prompt": "查看待办 WI-SHIP-102 详情"
            },
            {
              "id": "start_wi_102",
              "label": "开始处理",
              "style": "primary",
              "execution": {
                "tool": "work_items",
                "params": { "session_id": "m0_wh01", "op": "start", "item_id": "WI-SHIP-102" }
              },
              "fallback_prompt": "开始处理待办 WI-SHIP-102"
            }
          ]
        }
      ]
    },
    "shortcuts": {
      "write_ops": [
        {
          "name": "WarehouseService.ship_order",
          "kind": "service_op",
          "description": "扣减库存并将订单置为已发运",
          "input_schema": {
            "type": "object",
            "properties": {
              "order_id": { "type": "string" },
              "qty": { "type": "integer" }
            },
            "required": ["order_id", "qty"]
          }
        },
        {
          "name": "SkuStock.adjust_damage",
          "kind": "entity_action",
          "description": "登记货损报废",
          "input_schema": {
            "type": "object",
            "properties": {
              "sku": { "type": "string" },
              "qty": { "type": "integer" },
              "reason": { "type": "string" }
            },
            "required": ["sku", "qty", "reason"]
          }
        }
      ],
      "readonly_ops": [
        {
          "service": "WarehouseService",
          "operation": "check_stock",
          "kind": "internal_service",
          "description": "查询本仓 SKU 可用库存",
          "input_schema": {
            "type": "object",
            "properties": { "sku": { "type": "string" } },
            "required": ["sku"]
          }
        }
      ],
      "entities": ["SkuStock", "SalesOrder", "WorkItem"]
    }
  },
  "interactions": []
}
```

---

### 3.2 Card 2：`entity`（对象详情 / 列表 / 聚合三视图卡）

- **何时产出**：`query_objects`、`work_items(op="get")`
- **视图模式**：`payload.view` 取值为 `"detail" | "table" | "aggregate"`：
  - `query_objects` 返回 `count == 1` 且无 `aggregate`（或 `work_items(op="get")`）→ 默认渲染 **`detail`**；
  - `query_objects` 返回 `0` 或多条记录 → 渲染 **`table`**；
  - `query_objects` 带 `aggregate` 参数 → 渲染 **`aggregate`**。

#### 3.2.1 `view = "detail"`（对象详情 + FSM 状态轨 + 关联对象 + 对象级动作）

```json
{
  "schema": "oo.card/v1",
  "card_type": "entity",
  "card_id": "card_ent_so102",
  "ontology": "warehouse_ops",
  "session_id": "m0_wh01",
  "mode": "live",
  "clock_now": "2026-12-16T23:45:00+08:00",
  "actor": {
    "actor_id": "human:wang_lei",
    "role": "WarehouseManager",
    "rls_tags": { "warehouse": "SH-01" }
  },
  "title": "SalesOrder · SO-102",
  "subtitle": "当前状态：confirmed",
  "payload": {
    "view": "detail",
    "entity_type": "SalesOrder",
    "primary_key_field": "order_id",
    "primary_key": "SO-102",
    "fields": [
      { "name": "order_id", "value": "SO-102", "type": "str", "masked": false, "rls": false, "ref_target": null },
      { "name": "warehouse", "value": "SH-01", "type": "str", "masked": false, "rls": true, "ref_target": null },
      { "name": "customer_id", "value": "CUST-88", "type": "str", "masked": false, "rls": false, "ref_target": "CustomerProfile" },
      { "name": "contact_phone", "value": "***", "type": "str", "masked": true, "rls": false, "ref_target": null },
      { "name": "sku", "value": "SKU-A", "type": "str", "masked": false, "rls": false, "ref_target": "SkuStock" },
      { "name": "qty", "value": 10, "type": "int", "masked": false, "rls": false, "ref_target": null },
      { "name": "status", "value": "confirmed", "type": "str", "masked": false, "rls": false, "ref_target": null }
    ],
    "fsm": {
      "status_field": "status",
      "current": "confirmed",
      "legal_next": ["shipped", "cancelled"],
      "transitions": {
        "draft": ["confirmed", "cancelled"],
        "confirmed": ["shipped", "cancelled"],
        "shipped": ["delivered"],
        "delivered": [],
        "cancelled": []
      }
    },
    "available_actions": [
      {
        "action": "SalesOrder.mark_shipped",
        "description": "标记订单已出库发运",
        "prefill": { "order_id": "SO-102" },
        "input_schema": {
          "type": "object",
          "properties": {
            "order_id": { "type": "string" },
            "tracking_no": { "type": "string" }
          },
          "required": ["order_id", "tracking_no"]
        }
      }
    ]
  },
  "interactions": [
    {
      "id": "follow_sku_a",
      "label": "查看关联库存 SKU-A",
      "style": "secondary",
      "execution": {
        "tool": "query_objects",
        "params": { "session_id": "m0_wh01", "entity": "SkuStock", "where": { "sku": "SKU-A" } }
      },
      "fallback_prompt": "查看库存 SKU-A 详情"
    }
  ]
}
```

#### 3.2.2 `view = "table"` 与 `view = "aggregate"`（摘要结构）

```json
{
  "view": "table",
  "entity_type": "SkuStock",
  "primary_key_field": "sku",
  "applied_filters": { "warehouse": "SH-01", "available__lt": 20 },
  "columns": [
    { "name": "sku", "type": "str", "masked": false, "ref_target": null },
    { "name": "available", "type": "int", "masked": false, "ref_target": null },
    { "name": "reserved", "type": "int", "masked": false, "ref_target": null },
    { "name": "unit_cost", "type": "float", "masked": true, "ref_target": null }
  ],
  "rows": [
    { "_entity_type": "SkuStock", "sku": "SKU-A", "available": 15, "reserved": 5, "unit_cost": "***" },
    { "_entity_type": "SkuStock", "sku": "SKU-C", "available": 4, "reserved": 0, "unit_cost": "***" }
  ],
  "count": 2,
  "limit": 50,
  "offset": 0,
  "has_more": false
}
```

```json
{
  "view": "aggregate",
  "entity_type": "SalesOrder",
  "applied_filters": { "status": "confirmed" },
  "metrics": [
    { "key": "order_count", "field": "*", "op": "count", "value": 14 },
    { "key": "total_qty", "field": "qty", "op": "sum", "value": 320 }
  ]
}
```

---

### 3.3 Card 3：`service`（只读查询结果 / 表单 / `dry_run` Diff 确认 / 执行回执卡）

- **何时产出**：`call_readonly_service`、`dry_run_action`、`invoke_action`（统一覆盖内部 `Service.@op`、单实体 `Entity.@action` 与外部只读服务/Agent）。
- **阶段状态**：`payload.phase` 取值为：
  - `"readonly_result"`：只读 `Service.@op(readonly=True)` 或外部只读查询结果（零账本写入）；
  - `"form"`：待人类填写/补全参数的强类型表单（由 `input_schema` 渲染）；
  - `"dry_run_preview"`：`SAVEPOINT` 沙盘推演结果——**展示字段级 Before/After Diff、预期触发的 `WorkItem`、与“确认执行”按钮**；
  - `"committed"`：写事务已落盘回执（附 `run_id`、实际 Diff、已派发的 Post-Commit `dispatched` 列表）；
  - `"rejected"`：被权限、FSM、`@invariant` 或参数校验拦截（清晰展示错误码与合规引导，严禁提示改代码）。

#### 示例 A：`phase = "dry_run_preview"`（高风险写操作沙盘 Diff 确认卡）

```json
{
  "schema": "oo.card/v1",
  "card_type": "service",
  "card_id": "card_svc_dry_91",
  "ontology": "warehouse_ops",
  "session_id": "m0_wh01",
  "mode": "live",
  "clock_now": "2026-12-16T23:45:00+08:00",
  "actor": {
    "actor_id": "human:wang_lei",
    "role": "WarehouseManager",
    "rls_tags": { "warehouse": "SH-01" }
  },
  "title": "沙盘预览 · WarehouseService.ship_order",
  "subtitle": "DRY_RUN（未落盘 · 请核对以下变更）",
  "payload": {
    "phase": "dry_run_preview",
    "target": {
      "name": "WarehouseService.ship_order",
      "kind": "service_op",
      "readonly": false,
      "description": "扣减库存并将订单置为已发运"
    },
    "params": { "order_id": "SO-102", "qty": 10 },
    "params_hash": "sha256:4b8e2f90a1c3",
    "run_id": "run_dry_0192ab",
    "invariants_passed": true,
    "return_value": { "shipment_id": "SHP-SO-102", "sku": "SKU-A", "qty": 10 },
    "diffs": [
      {
        "entity_type": "SkuStock",
        "entity_id": "SKU-A",
        "op": "UPDATE",
        "changes": [
          { "field": "available", "before": 50, "after": 40, "masked": false },
          { "field": "reserved", "before": 0, "after": 10, "masked": false }
        ]
      },
      {
        "entity_type": "SalesOrder",
        "entity_id": "SO-102",
        "op": "UPDATE",
        "changes": [
          { "field": "status", "before": "confirmed", "after": "shipped", "masked": false }
        ]
      },
      {
        "entity_type": "WorkItem",
        "entity_id": "WI-LOG-102",
        "op": "CREATE",
        "changes": [
          { "field": "to_target", "before": null, "after": "LogisticsService", "masked": false },
          { "field": "summary", "before": null, "after": "通知物流揽收 SO-102", "masked": false }
        ]
      }
    ],
    "dispatched": [],
    "error": null
  },
  "interactions": [
    {
      "id": "commit_ship_so102",
      "label": "确认提交执行",
      "style": "primary",
      "execution": {
        "tool": "invoke_action",
        "params": {
          "session_id": "m0_wh01",
          "action": "WarehouseService.ship_order",
          "params": { "order_id": "SO-102", "qty": 10 }
        },
        "params_hash": "sha256:4b8e2f90a1c3"
      },
      "fallback_prompt": "已核对 Diff，请正式执行 WarehouseService.ship_order(order_id='SO-102', qty=10)",
      "requires_confirm": false
    },
    {
      "id": "cancel_ship_so102",
      "label": "取消",
      "style": "secondary",
      "execution": null,
      "fallback_prompt": "取消本次出库操作"
    }
  ]
}
```

#### 示例 B：`phase = "readonly_result"`（只读 `Service.@op(readonly=True)` 结果卡）

```json
{
  "schema": "oo.card/v1",
  "card_type": "service",
  "card_id": "card_svc_ro_07",
  "ontology": "warehouse_ops",
  "session_id": "m0_wh01",
  "mode": "live",
  "clock_now": "2026-12-16T23:45:00+08:00",
  "actor": {
    "actor_id": "human:wang_lei",
    "role": "WarehouseManager",
    "rls_tags": { "warehouse": "SH-01" }
  },
  "title": "只读查询 · WarehouseService.check_stock",
  "subtitle": "零写事务 · 零账本写入",
  "payload": {
    "phase": "readonly_result",
    "target": {
      "name": "WarehouseService.check_stock",
      "kind": "service_op",
      "readonly": true,
      "description": "查询本仓 SKU 可用库存"
    },
    "params": { "sku": "SKU-A" },
    "params_hash": null,
    "run_id": null,
    "invariants_passed": null,
    "return_value": { "sku": "SKU-A", "available": 50 },
    "diffs": [],
    "dispatched": [],
    "error": null
  },
  "interactions": []
}
```

#### 示例 C：`phase = "rejected"`（规则拦截卡）

```json
{
  "phase": "rejected",
  "target": {
    "name": "WarehouseService.ship_order",
    "kind": "service_op",
    "readonly": false,
    "description": "扣减库存并将订单置为已发运"
  },
  "params": { "order_id": "SO-102", "qty": 999 },
  "invariants_passed": false,
  "diffs": [],
  "dispatched": [],
  "error": {
    "code": "OUT_OF_STOCK",
    "message": "Insufficient stock for SKU-A (requested 999, available 50)"
  }
}
```

---

## 4. 与 `oo-m0` MCP 的零破坏集成设计

### 4.1 保持 8 工具契约不变（不新增工具）
不新增单独的卡片工具，而是在现有 `oo-m0` 工具返回值中**附加标准顶层字段 `"card"`**（受会话参数 `emit_cards: bool = True` 控制；AI-only 调用方可直接忽略 `"card"` 或设 `emit_cards=False`）：

| 现有 `oo-m0` 工具 | 附加的确定性 `card` |
| :--- | :--- |
| `open_session` / `get_role_handbook` / `work_items(op="inbox")` | `card_type = "role"`（人类上岗工作台 + 实时收件箱） |
| `query_objects` / `work_items(op="get")` | `card_type = "entity"`（`detail` / `table` / `aggregate`） |
| `call_readonly_service` | `card_type = "service"`（`phase = "readonly_result"`） |
| `dry_run_action` | `card_type = "service"`（`phase = "dry_run_preview"`，含 `params_hash` 与确认意图） |
| `invoke_action` | `card_type = "service"`（`phase = "committed"` 或 `"rejected"`） |

### 4.2 DSH 传输协议约定（类比 `dsh-mermaid-renderer`）
- `/oo-run` 收到 `oo-m0` 返回的 `data["card"]` 后，**原样**以 fenced block 透传给 DSH 渲染端（严禁改写任何字段）：
  ````markdown
  ```oo-card
  { "schema": "oo.card/v1", "card_type": "entity", ... }
  ```
  ````
- DSH 卡片渲染插件注册识别 `oo-card` 代码块（或直接拦截 MCP Tool Result 中的 `card` 字段），按 `card_type` 分发到对应的 3 个轻量视图组件（`RoleCard` / `EntityCard` / `ServiceCard`）。

---

## 5. 分阶段实施路线（待本 RFC 审定后执行）

1. **Phase 1：纯确定性卡片构造器（`openontology/mcp/cards.py`）**
   - 用 Pydantic 定义 `CardEnvelope`、`CardActionIntent`、`RoleCardPayload`、`EntityCardPayload`、`ServiceCardPayload`，实现 `build_role_card` / `build_entity_card` / `build_service_card` 与 `params_hash` 计算及脱敏兜底。
   - 补全单测：校验 JSON Schema 合规性、脱敏字段零泄漏、`sandbox` 水印标志、`dry_run → invoke` `params_hash` 一致性。
2. **Phase 2：接入 `oo-m0` Worker 与 `m0_tools.py`**
   - 在 `OpenSessionParams` 增加 `emit_cards: bool = True`；各工具返回值附带确定性 `"card"` 字段；保持全部现有 179 条测试 100% 绿灯。
   - 同步更新 `~/.dsh/skills/oo-run/SKILL.md`（加入“人类上岗场景原样输出 ` ```oo-card ` 代码块，严禁改写卡片数值”规约）。
3. **Phase 3：对接 DSH 渲染端**
   - 调研本机 DSH 插件机制（参考 `dsh-mermaid-renderer`），实现识别 `oo-card` 协议的 `RoleCard` / `EntityCard` / `ServiceCard` 三个前端渲染组件与受控按钮回流。
