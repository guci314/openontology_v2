# 零售 O2C × BottleCRM 真实接入说明（Real FDE Integration）

> 目标：把零售订单到回款 Runtime 的「老 CRM」从内存假实现升级为**真实 BottleCRM（Django + SQLite）**
> 接入，同时保持零侵入（不改老系统源码/表结构）、零事务内网络 IO、零轮询与严格信任边界。
>
> 涉及文件：
> - 纯 PIM 大脑：[examples/retail_o2c/domain/retail_o2c_domain.py](../examples/retail_o2c/domain/retail_o2c_domain.py)
> - 离线确定性身体：[examples/retail_o2c/runtime/retail_runtime.py](../examples/retail_o2c/runtime/retail_runtime.py)（内存假 CRM，单测/离线基线）
> - **真实身体**：[examples/retail_o2c/runtime/retail_bottlecrm_runtime.py](../examples/retail_o2c/runtime/retail_bottlecrm_runtime.py)（真实 BottleCRM 驱动：客户/订单/发票/回款）
> - **真实飞书骨架**：[examples/retail_o2c/runtime/feishu_organ.py](../examples/retail_o2c/runtime/feishu_organ.py)（开放平台 tenant_access_token + 交互卡片 + 事件回调；离线 fake transport 可证伪）
> - 测试：[tests/test_retail_bottlecrm_runtime.py](../tests/test_retail_bottlecrm_runtime.py)、[tests/test_feishu_organ.py](../tests/test_feishu_organ.py)

---

## 1. 真实系统事实（已实测）

| 项 | 事实 |
| :--- | :--- |
| 系统 | BottleCRM（django-crm 1.44.0）真实本地实例 |
| 数据库 | `/Users/guci/work/open-ontology/vendor_crm/bottlecrm.sqlite3`（SQLite，Django schema） |
| 关键表 | `accounts`（客户主数据）、`orders`（销售订单）、`opportunity`、`invoice`、`payment`、`organization` |
| 真实数据 | `accounts=3`（Acme China Manufacturing / Northwind Trading / Southstar Medical，phone 均 NULL）、`orders=0`、`invoice=0` |
| 订单状态枚举 | `DRAFT / ACTIVATED / COMPLETED / CANCELLED`（`orders/models.py::ORDER_STATUS`） |
| 基线 hash | `4a6c51da5e14079a598b3565b06eff886e8073d6ba9c545d867ee1619ccc8130`（所有验证完成后保持一致） |
| 连接方式 | 读：SQLite `file:...?mode=ro` URI（**只读**）；写：COMMIT 后单条 `UPDATE`/`INSERT` + 独立回读核验 |
| 环境变量 | `BOTTLECRM_DB` 可覆盖 DB 路径（生产部署推荐）；缺省为仓库内 vendored 路径 |

---

## 2. 接线架构

```mermaid
flowchart LR
    subgraph BRAIN["纯 PIM 大脑（零 SQL / 零 IO）"]
        CP["CustomerProfile"]
        SO["SalesOrder"]
        WI1["WorkItem → LegacyCrmService"]
        WI2["WorkItem → LegacyCrmOrderService"]
    end
    subgraph BODY["Runtime 身体（PSM）"]
        BUS["Post-Commit 推送总线"]
        AD1["BidirectionalSyncAdapter<br/>Crosswalk + LastSyncedShadow + CAS"]
        AD2["ServiceAdapter<br/>push_order_status"]
    end
    subgraph CRM["真实 BottleCRM（零侵入）"]
        ACC[("accounts")]
        ORD[("orders")]
    end
    WI1 --> BUS --> AD1
    WI2 --> BUS --> AD2
    AD1 -->|只读 SELECT / 单条 UPDATE| ACC
    AD2 -->|upsert + 回读| ORD
    ACC -->|uplink 经 OSDK @action| CP
    ORD -.->|订单状态回写| SO
```

两条链路的共同约束：

1. **事务内不碰外部系统**：动作事务内只写 `WorkItem`，COMMIT 后由 Post-Commit 总线在事务外推送适配器；
2. **适配器独占老系统访问**：大脑侧看不到 SQL / 表名 / 老系统字段；
3. **单写 + 回读核验**：每次外部写后都用独立 `mode=ro` 回读比对，偏差转 `SettlementError` → WorkItem `REJECTED`。

---

## 3. 字段映射

### 3.1 客户主数据：`accounts` ↔ `CustomerProfile`（双向）

| BottleCRM `accounts` | 大脑 `CustomerProfile` | 方向 | 说明 |
| :--- | :--- | :--- | :--- |
| `id`（32 hex） | `customer_id = "CUST-" + id` | Crosswalk | 只存在于适配器内部映射表，不落大脑表 |
| `name` | `name` | 双向 | 共享主数据 |
| `phone`（NULL 视为 ""） | `phone` | 双向 | 大脑更新经 WorkItem 下行；CAS 保护 |
| `org_id` | `org = "HQ"` | 上行常量 | 单租户 demo；多租户扩展点 = org 映射表 |
| `industry` / `annual_revenue` / `email` | — | 不同步 | 不进入本域业务字段 |
| — | `level` / `credit_limit` / `ai_churn_risk` | 仅大脑 | **大脑自有字段绝不外泄**（写白名单仅 name/phone） |

防回声：`LastSyncedShadow` 记住已同步值，CRM 回流的自己写出去的值被跳过（实测重放 `pushed=0 / skipped=3`）。
CAS：大脑下推前用 `expected_before` 与 CRM 现值比对，外部被偷改则 `CAS_CONFLICT`，WorkItem `REJECTED`、CRM 现值不被覆盖。

### 3.2 订单状态：`SalesOrder.status` → `orders`（单向回写，upsert）

| 大脑 `SalesOrder.status` | BottleCRM `orders.status` | 附加字段 |
| :--- | :--- | :--- |
| `draft` | `DRAFT` | — |
| `confirmed` | `ACTIVATED` | `activated_date = 今天` |
| `delivered` | `COMPLETED` | `shipped_date = 今天` |
| `overdue` | `ACTIVATED` | — |
| `cancelled` | `CANCELLED` | — |

upsert 键：`(org_id, order_number = 大脑 order_id)`；`account_id` 由 WorkItem payload 的 `customer_id` 去掉 `CUST-` 前缀得到；
`total_amount = subtotal = payload.amount_total`、`currency = CNY`、`description = changes JSON`、`id = uuid4().hex`；
billing/shipping 的 NOT NULL 列填空串；写完 `mode=ro` 回读核验 status/account_id/currency/total_amount 一致。

触发动作：`issue_invoice`（invoice_status=issued）、`register_payment`（需显式 `order_id`）、`allocate_payment`（仅本次核销使发票全额结清）。
未知客户 → `ACCOUNT_NOT_FOUND_IN_CRM`；未知状态 → `UNKNOWN_ORDER_STATUS`；均显式拒收不静默。

### 3.3 发票 / 回款：`Invoice` / `Payment` → CRM `invoice` / `payment`

新增 `LegacyCrmInvoiceService`（两个副作用 op），由 `issue_invoice` / `allocate_payment` 的可选参数
`crm_invoice_work_item_id` / `crm_payment_work_item_id` 在**事务内只入队**，COMMIT 后推送驱动真写：

| 大脑事件 | WorkItem op | CRM 写入 |
| :--- | :--- | :--- |
| `issue_invoice` | `push_invoice` | `invoice` 表 upsert（按 `org_id + invoice_number=大脑 invoice_id`）：total/subtotal=amount、amount_due=amount、amount_paid=0、status=`Sent`、due_date、currency、client_name=account.name、public_token=uuid4().hex；未收款 |
| `allocate_payment`（含部分核销） | `push_payment` | `payment` 表幂等插入（`invoice_id + reference_number="{payment_id}:{allocation_id}"`）；随后重算 `invoice.amount_paid/amount_due`：0→`Sent`、未清→`Partially_Paid`、全额→`Paid` 并写 `paid_at` |

状态映射：CRM `invoice.status` 只用 `Sent / Partially_Paid / Paid`（BottleCRM 原生枚举子集）；
`payment_method` 由大脑 `channel` 映射（BANK→BANK_TRANSFER、CASH→CASH、CREDIT_CARD→CREDIT_CARD、其他→OTHER）。
每次写入后都用 `mode=ro` 独立回读校验，偏差 `SettlementError(READBACK_MISMATCH)`；重复推送幂等不重复建单。

---

## 4. 零侵入与安全保证

1. **不改老系统源码 / 表结构**：只使用 BottleCRM 原生表与原生状态枚举，直接 SQLite 读写（v1 的 `real_crm_unplug_demo` 同路线）。
2. **读永远只读**：所有读取走 `file:...?mode=ro` URI，物理上无法意外写库。
3. **写只发生在事务外**：驱动由 Post-Commit WorkItem 推送调用，绝不进入大脑 DB 事务。
4. **单写 + 回读核验**：`write_account` / `upsert_order` / `push_invoice` / `push_payment` 写后立即独立回读比对，偏差抛 `SettlementError` 并拒收 WorkItem。
5. **CAS + 回声抑制**：见 §3.1。
6. **真实 DB 零改动证明**：pytest 与验证全部使用 **DB 临时副本**（`build_sandbox_runtime()`），并断言真实 DB 的 sha256 前后不变（基线 `4a6c51da…9ccc8130`），`accounts=3 / orders=0 / invoice=0 / payment=0` 保持原样。

---

## 5. 工厂与验证方法

| 工厂 | 用途 | 连接目标 |
| :--- | :--- | :--- |
| `build_runtime(db_path=None)` | 生产装配 | 真实 BottleCRM DB（`$BOTTLECRM_DB` > vendored 默认路径；缺失/非法 DB 显式报错） |
| `build_sandbox_runtime()` | MCP 验证 / 测试 | 真实 DB 的临时副本（`mkdtemp`，`atexit` 清理），真实 DB 只被读取一次用于拷贝 |

```bash
# 全仓回归（58 passed）
cd /Users/guci/work/openontology_v2 && python3 -m pytest -q

# 真 AI-FDE MCP：注意 factory="build_sandbox_runtime"，保证不写真实企业库
#   mcp__oo-fde__list_unbound_targets(runtime_module="examples.retail_o2c.runtime.retail_bottlecrm_runtime", factory="build_sandbox_runtime")
#   mcp__oo-fde__verify_wiring(...)
#   mcp__oo-fde__verify_sync_adapter(..., service_name="LegacyCrmService",
#          sample_rows=<真实 accounts 行>, external_id_field="id", factory="build_sandbox_runtime")
#   mcp__oo-fde__verify_push_flow(..., factory="build_sandbox_runtime")
#   mcp__oo-fde__inspect_ledger(..., factory="build_sandbox_runtime")
```

验证结果（Lead 复验；长驻 oo-fde MCP 进程有模块缓存，最终验收用**同一批 `fde_tools` 函数在全新进程**执行，结果与真 MCP 一致，DSH 重启后可直接复现）：

| 工具 | 结果 |
| :--- | :--- |
| `list_unbound_targets` | `unbound_count=0, ready=true` |
| `verify_wiring` | `ok=true`，4 roles / **4 services**（含 `LegacyCrmInvoiceService`）/ 3 agents 全绑 |
| `verify_sync_adapter` | `passed=true, initial_pushed=3, replay_pushed=0, replay_skipped=3`（真实 3 个 account，回声抑制幂等） |
| `verify_push_flow` | 8 步全 COMMITTED；dispatch：`CARD → FeishuApprovalBot`、`WI-ORDER → LegacyCrmOrderService`、**`WI-INVOICE → LegacyCrmInvoiceService(push_invoice)`**、**`WI-PAYMENT → LegacyCrmInvoiceService(push_payment)`**；Clock 扫描 COMMITTED |
| `inspect_ledger` | 14 条全部 `COMMITTED`；证伪用例另有预期 `REJECTED`（如 `ORDER_NOT_BILLABLE`） |

真写证据（sandbox 副本 `WorkItem.complete.result_payload` 回读）：CRM invoice `888 / Sent / CNY / due 2027-01-11` → 回款后 `amount_paid=888 / amount_due=0 / status=Paid / paid_at`；CRM payment `888 / BANK_TRANSFER / reference=PAY:ALLOC`；CRM order `ACTIVATED`。

---

## 6. 部署与扩展点

1. **生产切换**：设置 `BOTTLECRM_DB=/path/to/bottlecrm.sqlite3`（或调用 `build_runtime(db_path=...)`）；Django 正在运行时建议用副本/只读副本做验证，生产写回需评估 SQLite 锁与 Django 事务（更稳妥的是后续换 HTTP/ORM 驱动，工厂签名不变）。
2. **真实 HTTP 驱动替换点**：`BottleCrmDriver` 的 `read_account` / `write_account` / `upsert_order` / `push_invoice` / `push_payment` 方法即可替换为 BottleCRM REST/JSON-RPC 客户端；适配器层（Crosswalk/CAS/回声/回读）完全不变。
3. **多租户**：`_account_ext_to_onto` 中把常量 `"HQ"` 替换为 `org_id → org tag` 映射即可，RLS 语义自动生效。
4. **发票/回款同步（已实现）**：见 §3.3，`LegacyCrmInvoiceService.push_invoice / push_payment` 已真写 `invoice` / `payment` 表并回读核验。
5. **飞书审批（真实骨架已就位）**：`examples/retail_o2c/runtime/feishu_organ.py` 提供 `FeishuOpenApiClient`（tenant_access_token + `im/v1/messages` 交互卡片，`$FEISHU_APP_ID/$FEISHU_APP_SECRET`）与 `FeishuOpenApiOrganAdapter`（Post-Commit 发卡、保持 WorkItem OPEN 等人工回调、发送失败 REJECTED、`handle_callback` 处理 `url_verification` 与 card action 并经 OSDK 调 `RetailApprovalCard.apply_approval_decision`）。无凭据时自动回退确定性 `FeishuOrganAdapter`；`build_sandbox_runtime()` 永远用确定性 organ。**本轮仅离线 fake transport 证伪，未发起任何真实网络请求，也未提供真实凭据。**
