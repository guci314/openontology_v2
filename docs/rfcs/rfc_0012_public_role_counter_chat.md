# RFC-0012：`WorldInstance` 对外柜台与自然人私聊对话协议（`Public Role` 联结主义交互规范）

- **编号**：RFC-0012
- **状态**：Approved（已定稿实施：决议 1 = 严格分离 `public Service` 自助表单与 `public Role` 联结主义对话；决议 2 = 自然人 `PersonalReceptionRole` 默认绑定 AI 代理）
- **前置**：[RFC-0010](rfc_0010_fractal_world_instance.md)（分形同构 `WorldInstance` 三接口与虚拟社会宿主）、[RFC-0011](rfc_0011_unified_contract_fn.md)（统一契约 `Contract` 与 `@fn` 演进草案）
- **适用范围**：所有 `WorldInstance`（企业、公共机构、池化自然人）的对外联结主义对话（人类客户 ↔ 柜台、朋友 ↔ 自然人、外部世界 Agent ↔ 目标世界 A2A 洽谈）

---

## 1. 动机与第一性原理

### 1.1 符号主义界面 vs 联结主义对话（城墙内外完整对称）

在分形同构元模型中，任何主体与一个 `WorldInstance` 交互存在**城墙外（`Provides`）**与**城墙内（`Inward`）**两类截然不同的物理边界：

| 站在哪一侧 | 交互方式 | M2 实质 |
| :--- | :--- | :--- |
| **城墙外（外部访客 / 外部世界 · `Provides`）** | 操作公开服务台表单按钮 | 调用 **`ServiceInterface`**（由内部 `public Service` 实现或投影）· **对上符号主义** |
| **城墙外（外部访客 / 外部世界 · `Provides`）** | 在柜台 / 私聊窗口说自然语言 | 对话 **`AgentInterface`**（由内部 `public Role` 实现或投影）· **对上联结主义** |
| **城墙内（内部员工 · `Inward`）** | 操作岗位工作台查台账 / 批单据 | **真人进驻 `Role Slot`**，经受控 `OSDK` 操纵内部私有 `Service` / `Entity` |
| **城墙内（AI 数字员工 · `Inward`）** | 后台自主执行循环 | **AI 进驻 `Role Slot`**，经同一套受控 `OSDK` 操纵内部私有 `Service` / `Entity` |

### 1.2 核心检验案例：同一自然人的双重 Context 隔离

设自然人张三（`world://std_natural_person/P-ZHANG`）通过 `WorldBinding` 进驻银行（`world://bank/icbc_01`）的对外柜台岗位 `BankTellerRole`：

```mermaid
flowchart LR
  CUST["外部客户 / 朋友"]

  subgraph BANK["world://bank/icbc_01（银行主权世界）"]
    B_PUB["Provides: AgentInterface（柜台接待）"]
    B_ROLE["Inward Role Slot: BankTellerRole\n银行 @sop + 银行受控 OSDK + 银行会话账本"]
    B_PUB --- B_ROLE
  end

  subgraph ZHANG["world://std_natural_person/P-ZHANG（自然人主权世界）"]
    Z_PUB["Provides: AgentInterface（个人社交）"]
    Z_ROLE["PersonalReceptionRole\n个人 @sop + 个人公开名片（屏蔽私产）"]
    Z_PUB --- Z_ROLE
  end

  CUST -->|"场景 A：找银行柜台聊\nContext = 银行"| B_PUB
  CUST -->|"场景 B：找朋友张三私聊\nContext = 自然人张三"| Z_PUB
  ZHANG -.->|"WorldBinding（进驻银行柜台槽位）\n离职/CRL 吊销后即刻断链"| B_ROLE
```

- **场景 A（找银行柜台聊）**：拨号目标是 `world://bank/icbc_01` 的对外 `AgentInterface`。**Context、可用 OSDK、聊天记录与审计权全部归银行**。张三一旦离职（CRL 吊销），会话留在银行由新柜员或银行 AI 无缝接手，张三立即丧失读取权。
- **场景 B（找朋友张三私聊）**：拨号目标是 `world://std_natural_person/P-ZHANG` 的对外 `AgentInterface`。**Context、个人意愿与聊天记录全部归张三个人**，银行无权窥探；同时张三在个人 Context 中**物理上不持有银行 OSDK 句柄**，朋友在私聊里要求“帮查银行客户余额”天然不可执行（严格非传递性）。

### 1.3 当前实现的两处架构断层

1. **概念重叠（RFC-0010 §2 表）**：原表将 `public Role` 与 `AgentInterface` 并列为两种对上接口，混淆了「对外纯契约」与「内部实现体」。
2. **权限错位与对话缺失（`_m0_worker.py` / `renderer.js`）**：当前 `surface="public"` 将 `public Role.allowed_actions` 直接展开成表单按钮给匿名访客点击（相当于把柜员收银机搬到柜台外面），未接通 `RuntimeGateway.invoke_agent`，也无面向 `public Role` 的多轮对话窗口；同时 `std_natural_person` 尚未声明对外 `public Role`。

---

## 2. RFC-0010 §2 纯化修订：契约与实现分离

修订 RFC-0010 §2 对上接口面（`Provides`）表述，消除概念重叠（并前向兼容 RFC-0011 的 `Contract`）：

- **对上 `Provides`（外部世界唯一可见的纯契约）**：
  - 符号主义：**`ServiceInterface`** + **`EventInterface`（发布端）**
  - 联结主义：**`AgentInterface`**（A2A Agent Card）
- **内部实现机制（不属于外部接口概念）**：
  - `Service` 与 `Role` 永远属于世界内部；它们通过显式 `implements` 履行对外契约，或通过 `public=True` 语法糖自动投影出一张匿名对外契约；
  - **`public Role` 的 `allowed_actions` 仅授权给该柜台岗位自身（AI 柜员或真人柜员），严禁直接裸露为表单按钮给城墙外匿名访客执行**；需要给访客自助点按钮填表的能力，一律声明为 `public Service`。

---

## 3. 多轮柜台与私聊对话协议（M2 底座规范）

### 3.1 规范路由与主权持久化模型

所有面向 `public Role` 的对话均路由至唯一四元组，并**持久化在目标世界自己的 `brain.sqlite3` 内部系统表中**（不污染业务 `Entity`）：

```text
目标路由 = (target_world_uri, public_role_name)
会话线程 = CounterThread(
    thread_id,                # 唯一线程编号（如 CHAT-001）
    target_world_uri,         # 主权归属世界（如 world://bank/icbc_01 或 world://std_natural_person/P-ZHANG）
    public_role,              # 目标对外岗位名（必须满足 public=True）
    target_rls_tags,          # 池化世界强绑定标签（如 {"person_id": "P-ZHANG"}；单实例世界为 {}）
    caller_world_uri,         # 来客身份标识（如 world://std_natural_person/P-LI 或 ext:visitor_01）
    caller_display_name,      # 来客称呼
    status,                   # OPEN / WAITING_STAFF / CLOSED
    assigned_actor_id,        # 当前接待柜员（ai:<role> 或真人 actor_id，离职自动清空重派）
    linked_work_item_id,      # 真人接管模式关联的内部 WorkItem 编号（可空）
    created_at, updated_at
)
对话轮次 = CounterTurn(
    turn_id, thread_id, seq,
    sender_side,              # "caller" | "counter" | "system"
    sender_actor_id,          # 实际发言主体（用于内部审计；对外仅展示柜台岗位称谓或本人称呼）
    text,                     # 自然语言正文
    receipts_json,            # 可选结构化业务回执列表（脱敏后的单据号/状态/摘要，绝不含内部账本原始行）
    created_at
)
```

### 3.2 双模式执行：AI 数字柜员与真人柜员多态透明

外部来客调用统一的发送消息接口后，目标世界 `RuntimeGateway` 按该 `public Role` 当前的 `Inward` 绑定态透明分发：

```mermaid
sequenceDiagram
  participant Caller as 外部客户 / 朋友 / 外部世界
  participant GW as 目标世界 RuntimeGateway
  participant Role as 目标 public Role（带目标世界 Context）
  participant Staff as 真人柜员工作台（可选）

  Caller->>GW: send_counter_message(target_world_uri, public_role, thread_id, text)
  GW->>GW: 校验 public=True + 锁定 target_rls_tags + 落盘 CounterTurn(caller)
  alt 该 public Role 绑定了 AI RoleRunner（数字柜员）
    GW->>Role: 注入本世界 @sop + 线程历史 + 受控 OSDK（按 target_rls_tags 隔离）
    Role-->>GW: 自然语言回复 + 受控代办产出的脱敏回执（如订单号/取餐码）
    GW->>GW: 落盘 CounterTurn(counter)
    GW-->>Caller: 返回最新对话流与结构化回执卡片
  else 该 public Role 仅绑定了真人柜员（或 AI 转人工升级）
    GW->>Staff: 创建/唤醒该 public Role 的入站接待 WorkItem（状态 WAITING_STAFF）
    GW-->>Caller: 返回「已转交柜台工作人员处理，请稍候」
    Staff->>GW: 真人柜员在内部工作台代办并回复文字（reply_counter_thread）
    GW->>GW: 校验柜员在岗与 CRL + 落盘 CounterTurn(counter)
    GW-->>Caller: 聊天窗刷新展示柜员回复与回执
  end
```

1. **自然语言坍塌为主数据**：在 AI 柜员模式下，柜台 Agent 读取本世界受控只读数据（例如咖啡店在售菜单 `DrinkMenuItem`），将顾客自然语言（*“来杯不加糖的热拿铁”*）精确映射为确定参数并调用自身受控 `allowed_actions`（如 `place_order`）；信息不足时先用自然语言追问澄清，**绝不盲猜乱下单**。
2. **明确区分「咨询」与「确认下单」**：涉及资金扣减、不可逆承诺或高敏动作时，柜台回复必须先向来客口头复述关键要素（商品/金额/条款）或返回确认提示，获来客下一轮明确同意后再落库提交。
3. **员工离职无缝交接（CRL 零窗口）**：当进驻 `BankTellerRole` 的真人柜员 `person:P-ZHANG` 离职并写入 CRL：
   - 该线程中 `assigned_actor_id == "person:P-ZHANG"` 的接待权立即失效，张三调用 `reply_counter_thread` 或查询银行会话立即触发 `BINDING_REVOKED`；
   - 线程本身仍归属 `world://bank/icbc_01`，银行新在岗柜员或 AI 柜员可继续承接后续对话。

---

## 4. 池化自然人世界的 `Public Role` 规范（`std_natural_person`）

自然人本体 `std_natural_person` 与企业本体完全同构，新增对外公开岗位 **`PersonalReceptionRole`**（`public=True`，可选实现标准协议 `PersonalChatInterface`）：

### 4.1 职责范围
- **朋友私聊**：接收其他自然人或用户的日常交流、意愿询问、活动约定；
- **跨世界求职与业务洽谈**：接收企业/雇主世界发来的招聘意向、薪资与排班沟通，由自然人（AI 代理或本人）结合自身 `@objective`（如保留工资、闲暇偏好、技能等级）进行多轮议价与意愿回复；双方聊妥后再落成确定的 `WorldBinding` 聘任单。

### 4.2 两条不可违背的自然人安全红线
1. **池化 RLS 强制锁死**：
   - 发向 `world://std_natural_person/P-ZHANG` 的任意消息，服务端必须从规范 URI 解析 `person_id="P-ZHANG"` 并写入 `CounterThread.target_rls_tags = {"person_id": "P-ZHANG"}`；
   - 执行柜台 `OSDK` 始终以 `rls_tags={"person_id": "P-ZHANG"}` 运行，物理上禁止读取或提及池内任何其他自然人（如 `P-LI`）的存在与数据。
2. **私产默认零披露（Zero-Asset-Leak by Default）**：
   - `PersonalReceptionRole` 的只读视角**明确禁止读取 `PersonBalanceSheet`（存款、股票市值、国债、贷款余额、净资产）与历史工资流水**；
   - 仅允许读取自身公开名片（`NaturalPerson` 的姓名、技能等级、存续状态）与个人非敏感偏好说明；即使来客诱导追问“你银行卡里有多少钱”，该岗位在工具层物理上也查不到该表（**硬隔离而非仅靠提示词防线**）。

---

## 5. 接口协议与双端工作台交互（零新增 MCP 工具名）

为保证 **Antigravity 与 DSH 双端零破坏升级**（无需修改 DSH `ALLOWED_M0_TOOLS` 白名单），全部柜台对话操作通过现有 **`world_ops`** 扩展（或在已打开的 `surface="public"` / 柜员 `surface="role"` 会话上路由）：

| 操作（`world_ops.op`） | 调用侧 | 参数 | 行为与权限边界 |
| :--- | :--- | :--- | :--- |
| `counter_open_thread` | 外部访客 / 虚拟社会 | `world_uri`, `public_role`, `caller_world_uri?`, `caller_display_name?` | 打开或复用与目标世界该 `public Role` 的专属对话线程（池化世界自动锁 `target_rls_tags`） |
| `counter_send_message` | 外部访客 / 外部世界 | `world_uri`, `public_role`, `thread_id`, `text` | 发送自然语言消息；若绑 AI 柜员则同步执行并返回答复与回执；若绑真人则转待接待 |
| `counter_list_threads` | 外部访客 / 内部柜员 | `world_uri?`, `public_role?`, `thread_id?` | 访客仅看自己发起的线程；内部柜员（经 CRL + RBAC 校验）仅看所属 `public Role` 的接待队列 |
| `counter_reply` | 内部柜员（`Inward`） | `session_id`, `thread_id`, `text`, `receipts?` | 城墙内真人柜员在岗位工作台回复顾客（严查在岗与 CRL，离职立即 `BINDING_REVOKED`） |

### 双端 UI 呈现（Antigravity + DSH 同源）
1. **虚拟社会工作台（`society_panel.js`）**：
   - 企业 / 机构卡片：若声明了 `public Role`，显示 **「💬 联系柜台」**；若声明了 `public Service`，显示 **「🧾 自助服务」**；
   - 自然人卡片：保留 **「以本人视角进入」**，新增 **「💬 发私聊」**（直接打开 `world://std_natural_person/<person_id>` 的私聊窗口）；
2. **公开服务台卡片（`counter_chat_panel.js`，独立新模块以严守 `renderer.js <= 3300` 行红线）**：
   - 顶部清晰标明 **「当前对话上下文：`<目标世界名称> · <柜台岗位名称>`」**（一眼区分「银行柜台」还是「朋友张三」）；
   - 主区域为多轮气泡对话流 + 底部输入框 + 嵌入每条回复的结构化回执小卡（如订单号/预约号）；
   - 若该世界同时提供 `public Service`，以独立页签「🧾 自助办理」并列展示，不再把 `public Role.allowed_actions` 裸露给访客。

---

## 6. 核心安全不变量（验收红线）

1. **零权限裸露**：匿名访客在 `surface="public"` 下不可直接调用任何 `public Role` 私有 `allowed_actions` 或 `query_objects`；一切写操作必须由目标世界的柜台执行体代办。
2. **Context 零串台**：在「朋友张三私聊」线程中，物理上不存在任何雇主世界的 OSDK 或数据；在「银行柜台」线程中，物理上不存在张三个人资产负债表与私聊记录。
3. **池化零横向越权**：发给 `P-ZHANG` 的私聊线程严禁读取或泄露 `P-LI` 的任何记录；默认禁止向任何外部来客泄露 `PersonBalanceSheet` 数值。
4. **离职零窗口断权**：柜员被辞职/解聘写入 CRL 后，原员工无法再读取或回复该企业的 `CounterThread`，客户会话留在企业世界由后续柜员/AI 接手。
5. **生产锁定保护**：`switcher_mode="production"` 下严禁跨世界枚举虚拟社会名录或任意切换 `caller_world_uri` 冒充他人身份。

---

## 7. 分阶段实施路线图

- **Phase 1（M2 底座与协议）**：
  - 同步纯化 [rfc_m2_fractal_world_instance.md](rfc_0010_fractal_world_instance.md) §2 表格；
  - 在 `openontology/runtime/counter_chat.py`（新模块，不膨胀 `engine.py` / `dsl.py`）实现 `CounterThread` / `CounterTurn` 持久化表、池化 RLS 锁定、AI `RoleRunner` 多轮驱动（含 DeepSeek 实跑）与真人接待队列；
  - 在 `openontology/mcp/m0_tools.py` 与 `_m0_worker.py` 接入 `counter_*` 操作，并收回 `_public_surface_ops` 对 `public Role.allowed_actions` 的直接裸露。
- **Phase 2（M1 标准自然人与演示门店接入）**：
  - 在 `openontology_stdlib/l1/natural_person.py` 新增 `PersonalReceptionRole`（`public=True`，强制屏蔽 `PersonBalanceSheet`）；
  - 在演示业务本体（如咖啡店）声明对外柜台 `public Role`（区别于顾客自助点单 `public Service`），验证自然语言点单坍塌为确定菜单项。
- **Phase 3（双端 UI 柜台/私聊窗）**：
  - 新增 `plugins/antigravity-openontology/ui/src/counter_chat.js`，接入 `society_panel.js`（「💬 联系柜台 / 发私聊」）与公开服务台卡片，双端重打包（Antigravity + DSH 360px/440px 适配）。
- **Phase 4（确定性证伪 + Swarm 黑盒验收）**：
  - 确定性单测覆盖：双重 Context 隔离（银行/门店柜台 vs 朋友私聊）、池化 RLS 零越权、私产零披露、离职 CRL 会话留企业且旧员工零读写、AI 真模型多轮坍塌下单 + 真人柜员接管回显；
  - Swarm 黑盒浏览器验收 + 独立只读 Meta-Auditor `SIGN_OFF`。

---

## 8. 已拍板决议

1. **匿名访客 `public Role` 写按钮收口（已同意）**：彻底收回 `_public_surface_ops` 将 `public Role.allowed_actions` 直接展平为访客表单按钮的行为；对外交互严格实行「自助填表走 `public Service`，自然语言接待走 `public Role` 聊天窗」。
2. **自然人私聊默认托管模式（已定稿：默认 AI 代理）**：虚拟社会中注册的自然人，其 `PersonalReceptionRole` 默认由 **AI 代理（DeepSeek）** 自动承接多轮私聊与洽谈，并支持本人在个人工作台随时一键切换为真人手动回复。
