# 零售订单到回款（Retail O2C）设计说明

> 交付形态：纯 PIM 大脑（`examples/retail_o2c/domain/retail_o2c_domain.py`）+ 企业 Runtime 身体（`examples/retail_o2c/runtime/retail_runtime.py`），
> 基于 OpenOntology v2 的 2×2 正交元模型与「Post-Commit WorkItem 自动推送」机制。
> 老 CRM 走 `BidirectionalSyncAdapter`（零 overlay 双向同步），飞书审批走
> `RetailApprovalCard(WorkItem) + FeishuApprovalBot(trust=organ)`，**零轮询、零事务内网络 IO**。

---

## 1. 目标与边界

| 项 | 说明 |
| :--- | :--- |
| 业务目标 | 零售全链路：建单 → 确认 → 发货 → 开票 → 回款 → 核销 → 结清；退货与折扣走分级审批 |
| 大脑（PIM） | `retail = Ontology("retail_o2c", extends=(o2c,))`，单调扩展 `std_o2c`，不覆盖任何基座概念 |
| 身体（PSM） | `build_runtime() -> OntologyRuntime`，绑定 Roles / ServiceInterfaces / AgentInterfaces / Clock |
| 老 CRM | 客户主数据**双向**同步（Crosswalk + LastSyncedShadow 防回声 + CAS）；订单状态**单向**回写（`push_order_status`） |
| 飞书审批 | 超阈值折扣 / 超授信 / 大额退货 → 飞书审批卡；人工裁决经唯一受控动作回写业务对象 |
| 不做什么 | 不修改老系统源码、不做停机洗库、不引入 ETL overlay 表、不在数据库事务内发网络请求 |

---

## 2. 2×2 正交矩阵

| 认知边界 \ 范式 | 符号主义（强类型 Schema） | 联结主义（自然语言 / 意图） |
| :--- | :--- | :--- |
| **中枢内部**（懂本体，经 OSDK 推演） | **Entity**：`RetailStore`、`Invoice`、`Payment`、`PaymentAllocation`、`SalesReturn`、`RetailApprovalCard(WorkItem)` + 继承 `CustomerProfile`/`SalesOrder`/`Delivery` | **Role**：`ArAccountant`（应收会计）、`RetailStoreManager`（店长）+ 继承 `SalesRep`/`SalesManager`，均带 `@sop` |
| **外周边界**（对本体论无知，经 WorkItem 隔离） | **ServiceInterface**：`LegacyCrmOrderService.push_order_status`、`LegacyCrmInvoiceService.push_invoice/push_payment`（新增）、`LegacyCrmService.patch_account`（继承）、`LawRagService.search_policy`（继承·只读） | **AgentInterface**：`FeishuApprovalBot`（`trust="organ"`，human/feishu）、`FinanceHuman`（organ）、`SupplierCorp`（counterparty） |

规模：**12 Entity / 4 Role / 4 ServiceInterface / 3 AgentInterface / 43 受控 Action / 2 全局 @invariant**。

---

## 3. 核心业务闭环

```mermaid
flowchart LR
    A[门店下单<br/>create_order] --> B[订单确认<br/>SalesOrder.confirm]
    B -->|超授信| C[飞书信用审批卡<br/>RetailApprovalCard]
    C -->|人工批准| B
    B --> D[发货<br/>create_delivery / complete_delivery]
    D --> E[开票<br/>issue_invoice]
    E --> F[回款登记<br/>register_payment]
    F --> G[核销分摊<br/>allocate_payment]
    G -->|全额核销| H[发票 settled<br/>回款 cleared]
    H --> I[回写老 CRM<br/>push_order_status]
    A -.->|折扣/退货超阈值| J[飞书审批卡]
    J -->|人工批准/驳回| K[受控回写<br/>apply_approval_decision]
```

关键状态机（由 `inspect_ontology` 确定性产出）：

```mermaid
stateDiagram-v2
    state Invoice {
        [*] --> issued
        issued --> settled
        issued --> voided
        settled --> [*]
        voided --> [*]
    }
    state Payment {
        [*] --> received
        received --> allocated
        received --> bounced
        allocated --> cleared
        allocated --> bounced
        cleared --> [*]
        bounced --> [*]
    }
    state SalesReturn {
        [*] --> requested
        requested --> approved
        requested --> rejected
        approved --> credited
        approved --> closed
        rejected --> [*]
        credited --> [*]
        closed --> [*]
    }
```

**金额守恒（全局 @invariant）**：任何一次受治理写入后，核销流水合计不得超过回款金额、不得超过发票金额；
`Payment.allocated_amount` / `Invoice.paid_amount` 必须与核销流水守恒；`Invoice.settled` 必须有足额核销支撑。
任何越界写入整笔事务回滚，并在追加式账本留下 `REJECTED` 记录。

---

## 4. 实体与动作清单

### 4.1 新增实体

| Entity | 主键 | 关键字段 | FSM |
| :--- | :--- | :--- | :--- |
| `RetailStore` | `store_id` | `name` / `org`(RLS) / `channel` / `region` | — |
| `Invoice` | `invoice_id` | `order_id(Ref)` / `amount` / `paid_amount` / `due_date` | `issued → settled \| voided` |
| `Payment` | `payment_id` | `customer_id(Ref)` / `amount` / `allocated_amount` / `channel` | `received → allocated → cleared`，`→ bounced` |
| `PaymentAllocation` | `allocation_id` | `payment_id(Ref)` / `invoice_id(Ref)` / `amount` | —（追加式核销流水） |
| `SalesReturn` | `return_id` | `order_id(Ref)` / `amount` / `reason` | `requested → approved \| rejected`；`approved → credited \| closed` |
| `RetailApprovalCard` | `item_id` | `approval_type` / `order_id(Ref)` / `return_id(Ref)` / `amount` / `decision` / `comment` | 继承 `WorkItem` 标准机 |

### 4.2 受控动作（节选）

| 动作 | 角色 | 业务语义 |
| :--- | :--- | :--- |
| `open_retail_store` | `RetailStoreManager` | 门店建档 |
| `create_order` / `SalesOrder.confirm` / `SalesOrder.cancel` | `RetailStoreManager`（及继承角色） | 建单/确认/取消（超授信 `CREDIT_LIMIT_EXCEEDED` 拦截） |
| `issue_invoice` | `ArAccountant` | 仅对 confirmed/delivered 订单开票（一单一票），可发 CRM 回写 WorkItem |
| `register_payment` | `ArAccountant` | 登记到账回款 |
| `allocate_payment` | `ArAccountant` | 核销分摊；全额时自动 `Invoice.settled` / `Payment.allocated`；校验客户一致 |
| `Payment.clear` / `Payment.bounce` / `Invoice.void` | `ArAccountant` | 清算 / 退回 / 作废（均带前置守卫） |
| `apply_discount` | `RetailStoreManager` | ≤500 元授权内折扣 |
| `create_return` / `SalesReturn.approve` / `reject` | `RetailStoreManager`/`ArAccountant` | 退货申请与审批（超阈值必须有已批准审批卡） |
| `request_discount_approval` / `request_credit_override_approval` / `request_refund_approval` | `RetailStoreManager` | 创建飞书审批卡（Post-Commit 自动推送） |
| `RetailApprovalCard.apply_approval_decision` | `FeishuApprovalBot` / `RetailStoreManager` | **唯一**审批回写入口；已关闭卡再裁决 → `APPROVAL_CARD_ALREADY_CLOSED` |
| `scan_overdue_invoices` | `ClockDaemon` / `ArAccountant` | 账期逾期扫描，幂等投递催收 WorkItem 给应收会计 |

---

## 5. 角色与 SOP

- **`ArAccountant`（应收会计）**：开票、登记回款、核销、清算、退款入账、逾期催收；`@sop reconcile_receivables` 规定「收到催收待办后跟催并办结留痕」。
- **`RetailStoreManager`（店长）**：建单确认、授权内折扣、退货申请、发起飞书审批；`@sop manage_store_orders` 明确「超授权必须发审批卡，人工裁决后经受控动作回写，严禁自审自批或绕过动作直接改状态」。
- 权限由 `Role.allowed_actions` 与 OSDK Actor 双重校验：越权调用直接 `PERMISSION_DENIED`，并记入账本。

---

## 6. 老 CRM 接入（寄生，零侵入）

### 6.1 客户主数据：双向同步

`BidirectionalSyncAdapter(service_name="LegacyCrmService", id_prefix="CUST-", uplink_action="sync_customer_from_crm", pk_param_name="customer_id")`

| 老 CRM 字段 | 大脑字段 | 说明 |
| :--- | :--- | :--- |
| `acct_id` | `customer_id`（加 `CUST-` 前缀） | Crosswalk 映射，只存在适配器内部 |
| `company_name` | `name` | |
| `phone_num`（含 `-`） | `phone`（纯数字） | 异构编码在适配器转换 |
| `tier_code`（1/2/3） | `level`（GOLD/SILVER/BRONZE） | |
| `initial_credit` | `credit_limit` | 仅上行映射 |
| — | `ai_churn_risk` 等大脑自有字段 | **永不出现在 CRM 映射中** |

- **上行**（CRM → 大脑）：只推送 delta，经受控 `@action sync_customer_from_crm` 写入；
- **下行**（大脑 → CRM）：`CustomerProfile.update_phone` 等在事务内只发 WorkItem（含 `expected_before` / `changes`），事务 COMMIT 后适配器执行「CAS 校验 → 单写外设 → 独立只读回读核验 → 更新 LastSyncedShadow」；
- **防回声**：自己写出去的回声被 `LastSyncedShadow` 识别并跳过（实测 replay `pushed=0 / skipped=2`）；
- **并发冲突**：外部被偷改 → `CAS_CONFLICT`，WorkItem `REJECTED`，**不覆盖** CRM 现值；
- **写后超时**：`reconcile_after_timeout` 先只读回读物理终态再裁决（Observe-Before-Retry），不盲重试重复下账。

### 6.2 订单状态：单向回写

`LegacyCrmOrderService.push_order_status(order_id, status, changes)` 是**唯一有副作用**的订单契约；
`issue_invoice` / `register_payment` / `allocate_payment` 只在事务内 enqueue WorkItem，
COMMIT 后由 `ServiceAdapter` 推送，适配器做单写 + 独立回读核验，偏差抛 `SettlementError` → WorkItem `REJECTED`。

> 内核语义提示：Post-Commit 推送与 WorkItem target 守卫要求适配器 Actor 角色 == WorkItem 的 `to_target`
> （或 `from_role`，`admin` 除外），因此该 ServiceAdapter 的 `actor_role` 固定为 `"LegacyCrmOrderService"`。

### 6.3 部署替换点

`read_external` / `write_external` 两个回调替换为真实老 CRM 的 HTTP/DB 驱动即可，适配器与大脑零改动。

---

## 7. 飞书审批接入

1. **M1 显式建模**：审批不是数据库 Trigger/隐式自动化，而是 M1 实体 `RetailApprovalCard(WorkItem)`
   （`approval_type = discount | refund | credit_override`）；在事务内创建，COMMIT 后 Post-Commit 自动推送。
2. **信任边界**：`FeishuApprovalBot` 声明 `trust="organ"`，只能绑定 `OrganAdapter`（错绑直接 `TRUST_BOUNDARY_MISMATCH`）。
3. **两种器官模式**：
   - 异步人工卡（默认）：`OrganAdapter(executor=None)`，WorkItem 保持 `OPEN`，卡片落在 `pending_commands`，等人点按钮；
   - `FeishuOrganAdapter.submit_decision(card_id, decision, comment)`：模拟飞书回跳事件，经 OSDK
     （`role=FeishuApprovalBot`，`rls_tags={"org":"HQ"}`）调用唯一受控动作 `RetailApprovalCard.apply_approval_decision`，
     在同一事务内完成「业务对象回写 + 审批卡置 COMPLETED/REJECTED + 账本入库」。
4. **分级授权阈值**：`DISCOUNT_APPROVAL_THRESHOLD = RETURN_APPROVAL_THRESHOLD = 500.0` 元；
   店长可直办 ≤500 的折扣/退货，超阈值必须走飞书审批卡。
5. **部署替换点**：`FeishuOrganAdapter` 内把 `submit_decision` 接到飞书开放平台事件回调即可；
   `pending_commands` 的投递处替换为「调用飞书发审批卡片 API」（事务外）。

```mermaid
sequenceDiagram
    participant OSDK as 门店店长 OSDK
    participant Brain as 大脑事务
    participant Bus as Post-Commit 总线
    participant Feishu as 飞书审批器官
    participant Human as 财务审批人
    OSDK->>Brain: request_discount_approval（事务内建卡）
    Brain-->>Bus: COMMIT 后释放 WorkItem
    Bus->>Feishu: 推送审批卡（零轮询）
    Feishu->>Human: 飞书卡片待办
    Human->>Feishu: 点击批准/驳回
    Feishu->>Brain: OSDK 调 apply_approval_decision
    Brain-->>Brain: 回写订单/退货 + 卡置 COMPLETED + 账本 COMMITTED
```

---

## 8. Runtime 装配

| Target | 适配器 | 说明 |
| :--- | :--- | :--- |
| `SalesRep` / `SalesManager` / `ArAccountant` / `RetailStoreManager` | `RoleRunner` | 4 个 Role 全部绑定，`rls_tags={"org":"HQ"}`，每 Role 独立确定性 LLM 桩 |
| `LegacyCrmService` | `BidirectionalSyncAdapter` | 客户主数据双向同步（Crosswalk / 防回声 / CAS） |
| `LegacyCrmOrderService` | `ServiceAdapter` | `push_order_status`，事务外推送 + 回读核验 |
| `LegacyCrmInvoiceService` | `ServiceAdapter` | `push_invoice` / `push_payment`（发票/回款落老 CRM），事务外推送 + 回读核验 |
| `LawRagService` | `ServiceAdapter` | 只读政策检索（走 `call_readonly_service`，不建 WorkItem） |
| `FinanceHuman` | `OrganAdapter(channel="feishu")` | 继承的财务信用审批器官 |
| `FeishuApprovalBot` | `FeishuOrganAdapter` | 零售审批卡器官 + 受控回写回调 |
| `SupplierCorp` | `CounterpartyAdapter` | 零信任 REA 信封（继承） |
| `ClockDaemon` | `clock.schedule_every(1 day)` | 每日应收账龄扫描（`scan_overdue_invoices`） |

```mermaid
flowchart TB
    subgraph PIM["纯 PIM 大脑（零 SQLAlchemy / 零 IO）"]
        ENT["12 Entity · 43 @action · 2 @invariant"]
        ROLE["4 Role（@sop）"]
        SVC["4 ServiceInterface（OpenAPI 3.1）"]
        AG["3 AgentInterface（organ / counterparty）"]
    end
    subgraph PSM["Runtime 身体（PSM）"]
        RT["OntologyRuntime + OSDK + 追加式账本"]
        BUS["Post-Commit 推送总线 + Clock"]
        RUN["RoleRunner × 4"]
        CRM["BidirectionalSyncAdapter（老 CRM 客户）"]
        CRMO["ServiceAdapter（老 CRM 订单回写）"]
        FS["FeishuOrganAdapter（飞书审批器官）"]
        CP["CounterpartyAdapter"]
    end
    CRM <-->|客户主数据| LEGACY["老 CRM"]
    CRMO -->|订单状态| LEGACY
    FS <-->|审批卡片/点击事件| FEISHU["飞书审批"]
    RT --> BUS
    BUS --> RUN
    BUS --> CRM
    BUS --> CRMO
    BUS --> FS
    RUN -->|仅经 OSDK| RT
    CRM -->|仅经 OSDK| RT
    CRMO -->|仅经 OSDK| RT
    FS -->|仅经 OSDK| RT
```

---

## 9. 验证证据

| 门禁 | 结果 |
| :--- | :--- |
| Builder `check_pim_gates` | `passed=true`，0 violation（Gate1 PIM 纯洁/子进程隔离、Gate4 trust、Gate5 防侧信道、FSM 活性） |
| Builder `simulate_scenario` | 正例 12/12 COMMITTED；反例命中 `CREDIT_LIMIT_EXCEEDED`、`ALLOCATION_EXCEEDS_PAYMENT_BALANCE`、`PERMISSION_DENIED`、`ILLEGAL_FSM_TRANSITION`；逾期扫描幂等 1→0 |
| AI-FDE `list_unbound_targets` | `unbound_count=0, ready=true` |
| AI-FDE `verify_wiring` | `ok=true`，4 roles / 4 services / 3 agents 全绑 |
| AI-FDE `verify_sync_adapter` | `passed=true`，首轮上行 3 条、重放推送 0/跳过 3（真实 BottleCRM accounts，回声抑制幂等） |
| AI-FDE `verify_push_flow` | 8 步全 COMMITTED；dispatch：`CARD → FeishuApprovalBot`、`WI-ORDER → LegacyCrmOrderService`、`WI-INVOICE → LegacyCrmInvoiceService.push_invoice`、`WI-PAYMENT → LegacyCrmInvoiceService.push_payment`；Clock `scan_overdue_invoices` COMMITTED |
| AI-FDE `inspect_ledger` | 14 条全部 `COMMITTED`；证伪用例另有预期 `REJECTED` |
| 全仓 pytest | **58 passed**（基线 23 + domain 11 + 离线 runtime 7 + BottleCRM 真接 8 + 飞书离线 9） |

> 已知既有环境缺陷（非本次引入）：长驻 MCP server 进程内对同一绝对路径 `.py` 第二次调用
> `simulate_scenario` 会命中 `index ... already exists`（基线 `o2c_domain.py` 同样复现）；
> 另外长驻 MCP server 会缓存 `sys.modules` 中的旧模块（新落盘模块需重启会话才能被真 MCP 加载）。
> 复验时重启 MCP server，或直接用等价 `fde_tools` 全新进程调用 / 直接跑 pytest。

---

## 10. 落地步骤

本交付已直接落在 `/Users/guci/work/openontology_v2`（沙箱放开后落盘）：

```bash
# 1) 全仓回归（58 passed：基线 23 + domain 11 + 离线 runtime 7 + BottleCRM 8 + 飞书 9）
cd /Users/guci/work/openontology_v2 && python3 -m pytest -q

# 2) 真 MCP 复验（离线确定性装配，不连外部系统）
#    mcp__oo-builder__inspect_ontology   module_path="examples.retail_o2c.domain.retail_o2c_domain"
#    mcp__oo-fde__list_unbound_targets   runtime_module="examples.retail_o2c.runtime.retail_runtime"
#    mcp__oo-fde__verify_wiring          runtime_module="examples.retail_o2c.runtime.retail_runtime"
#    mcp__oo-fde__verify_sync_adapter    runtime_module="examples.retail_o2c.runtime.retail_runtime"
#                                        service_name="LegacyCrmService"
#                                        sample_rows=LEGACY_CRM_SAMPLE_ROWS, external_id_field="acct_id"
#    mcp__oo-fde__verify_push_flow       runtime_module="examples.retail_o2c.runtime.retail_runtime", steps=[...]
#    mcp__oo-fde__inspect_ledger         runtime_module="examples.retail_o2c.runtime.retail_runtime", steps=[...]

# 3) 真接 BottleCRM 的 Runtime（真实老 CRM 驱动；验证时用 sandbox 工厂保证不写真实库）
#    见 docs/retail_bottlecrm_integration.md
#    runtime_module="examples.retail_o2c.runtime.retail_bottlecrm_runtime", factory="build_sandbox_runtime"
```

---

## 11. 设计取舍与后续扩展

1. **真实飞书对接（骨架已实现）**：`examples/retail_o2c/runtime/feishu_organ.py` 已提供 `FeishuOpenApiClient`（tenant_access_token + 交互卡片）与 `FeishuOpenApiOrganAdapter`（发卡 / 事件回调 / 受控回写）；配好 `$FEISHU_APP_ID/$FEISHU_APP_SECRET` 与事件回调地址即可上线，未提供凭据时自动回退确定性 `FeishuOrganAdapter`。
2. **真实老 CRM 对接（已实现）**：`examples/retail_o2c/runtime/retail_bottlecrm_runtime.py` 直连真实 BottleCRM SQLite（`accounts` 双向、`orders` 单向回写、`invoice`/`payment` 落库），详见 [retail_bottlecrm_integration.md](retail_bottlecrm_integration.md)；或替换 `read_external` / `write_external` 为 HTTP 驱动，Crosswalk 与 LastSyncedShadow 不变。
3. **信用临时提额**：当前 `credit_override` 审批通过后把客户 `credit_limit` 提升到订单金额（治理动作+账本留痕）；如需「仅本单生效」，可改为订单级覆盖字段或新增 `CreditOverrideRecord` 实体。
4. **发票部分核销状态**：当前用 `paid_amount` + `issued/settled` 表达部分核销；若财务报表需要显式 `partially_paid` 状态，可在 FSM 中追加状态并同步更新测试。
5. **阈值可配置**：`DISCOUNT_APPROVAL_THRESHOLD` / `RETURN_APPROVAL_THRESHOLD` 目前是模块常量；生产可改为 `Ontology` 配置或环境注入（PIM 保持纯声明，配置在装配层注入）。
6. **多组织/多门店 RLS**：当前示例统一 `org="HQ"`；`RetailStore` 已带 `rls_tag`，扩展多组织时按门店/组织注入 Actor 的 `rls_tags` 即可。
