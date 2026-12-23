# OpenOntology v4 总体架构文档

> **定位**：第一性原理驱动的企业/组织 **神经-符号双核世界模型（Neuro-Symbolic World Model）** 平台与运行内核。  
> **适用读者**：架构师、内核研发、Builder（领域建模师）、AI-FDE（前线部署工程师）与 M0 运行态集成方。  
> **关联文档**：[使用手册](user_manual.md) · [正确性保证方法论](correctness_assurance_methodology.md) · [RFC-0002 极简元模型](rfc_m2_v4_clean_metamodel.md) · [RFC-0003 DSH 三卡片协议](rfc_m0_dsh_card_protocol.md) · [RFC-0004 PIM 纯洁性与认知分治](rfc_m2_pim_purity_and_scale.md)

---

## 1. 第一性原理与架构宪法

OpenOntology 解决的核心问题是：**如何让概率性的 AI（联结主义）与确定性的业务规则/数据（符号主义）在企业级生产环境中安全、可审计、可扩展地协同工作。**

全系统建立在 **6 条不可违背的架构宪法**之上：

1. **强耦合共享状态 vs 弱耦合类 Actor 协作**
   - **本体内部（强耦合）**：共享同一份事务性领域状态真源（`Entity`），受本地 ACID 事务、状态机（FSM）与全局不变量（`@invariant`）硬保护。
   - **跨本体 / 对外边界（弱耦合）**：不共享状态，通过显式契约（`ServiceInterface` / `AgentInterface`）以类 Actor 方式通信，物理隔离内部实体结构。
2. **符号主义与联结主义完全对称**
   - 对内：`Service`（确定性符号主体）与 `Role`（自主联结主体）同为一等公民，共享同一套 `Entity` 真源，通过 `public = True` 或继承契约声明对外可见面。
   - 对外：`ServiceInterface`（OpenAPI 3.1）与 `AgentInterface`（A2A Agent Card）完全对称，**统一经 `onto.use(...)` 声明，不再强拆内部器官/外部对手方**。
3. **间接操控与物理工具隔离（绝不靠 Prompt 软约束）**
   - 无论是本体内由 AI 上岗的岗位 Agent（`OpenAIAgentsRoleRunner`），还是面向人类用户的 M0 自然语言界面（DSH `oo-m0` Preset），**物理上只能通过受控接口（OSDK / `RuntimeGateway`）间接操作世界**，绝不允许直连底层数据库、读写源码或执行宿主机 Shell。
4. **大脑零事务内网络 IO、零轮询、零 Overlay 镜像表，且符号/联结异步彻底正交**
   - `OntologyRuntime`（大脑）只做纯本地计算与本地数据库事务。
   - **符号主义异步（OpenAPI 3.1）**：事务内通过 `tx.emit_service_call(ServiceInterface, op, ...)` 写入 `ontology_outbox`（事务发件箱），事务 `COMMIT` 后由 Outbox 总线可靠发出，外部系统异步回调通过公开 `Service` 上的 `@webhook`（导出为标准 OpenAPI 3.1 `webhooks`，自动幂等去重）进入；若机器重试耗尽进入 `DEAD_LETTER`，可自动生成一条 `WorkItem` 告警交给内部 `Role` 介入。
   - **联结主义异步（A2A `Task` = `WorkItem`）**：`WorkItem` 彻底纯化为面向自主主体（内部 `Role` 与外周 `AgentInterface`）的异步任务信封，支持 `assignee_actor_id` / `claimed_by` / `release()` 与可选结构化回执模型（`__result_model__`）；`WorkItem` 终态回执（`COMPLETED`/`REJECTED`）**只路由给内部 `Role` 消费**（唤醒 `RoleRunner` 或进入 Role 卡片回执收件箱），严禁与符号 `Service` 交叉污染。
5. **单一事实真源与确定性投影（零幻觉 UI / 文档）**
   - 纯 Python PIM 代码是唯一真源；OpenAPI 3.1（含 `webhooks`）、A2A Agent Card、MCP Tools、人性化三视图 Mermaid（服务边界 / 纯领域模型 / 中文 UML 泳道活动图）以及 M0 **四卡片（`oo.card/v1`：Role / Entity / Service / Mailbox）** 全部由内核确定性投影生成，严禁 LLM 手编数值、状态或架构图。
6. **PSM 透明原则（对纯 PIM 与一线业务人员完全隐形的基础设施抽象）**
   - **核心公理**：PSM（持久化存储、遗留系统双向镜像、Crosswalk 映射、发件箱队列、沙盘熔断器与网络适配）是系统的“发动机与内存”，**必须对纯 PIM 领域模型与日常 M0 业务操作员保持 100% 透明不可见**。一线业务员在工作台与预演卡片上只看到纯粹的业务对象、状态与真实商业外部承诺（如向银行发起打款、向外部审批人发单）；遗留 ERP 的影子单号、同步版本号、同步状态及后台镜像指令严禁侵入 PIM 实体字段，也不得暴露在常规业务卡片界面上。
   - **唯二开盖边界**：只有两类场景允许打开“引擎盖”查看 PSM 同步状态——① **AI-FDE / IT 运维诊断与波普尔物理证伪**（`openontology_fde` 检查 `Crosswalk`、`ontology_outbox` 与 `ΔS_ext` 对账）；② **不可自愈故障亮红灯**（同步重试耗尽进入 `DEAD_LETTER` 时向运维通道抛出异常告警）。
   - **区分商业凭证与 IT 影子映射**：跨企业真实商业凭证（如快递运单号、税务发票号、银行回单号）属于业务世界本身，归属 PIM；遗留软件内部生成的影子主键与同步状态纯属 IT 设施，归属 PSM。
   - **战略演进前提**：PSM 透明是 OpenOntology 未来演进**主数据同一性算法（Master Data Entity Resolution）**与**数据主权（Data Sovereignty）**的根本前提——只有当上层本体与业务界面彻底无视底层物理主键与遗留库拓扑时，PSM 才能在底层动态合并/消歧多源主数据映射（ERP / CRM / WMS / IM），并在业务员零感知的前提下平滑切换企业数据主权（从依附旧系统镜像演进为本体掌控主权、旧系统降级或下线，或按合规要求迁移私有/加密/联邦存储）。

---

## 2. M2 极简元模型（6 个正交核心概念）

OpenOntology v4 将元模型收敛至最小完备的 **6 个正交概念**，彻底剔除 `ProvidedPort`、`RequiredPort`、独立 `@query`、`overlay`、`Automation` 及强制 `organ/counterparty` 分类负担。

### 2.1 2×2 对称矩阵 + 正交异步载体

| 层次 \ 范式 | **符号主义（Symbolic · 确定性）** | **联结主义（Connectionist · 自主决策）** |
| :--- | :--- | :--- |
| **弱耦合契约（跨边界）** | **`ServiceInterface`**<br>声明 `@op(readonly=True\|False)` → 确定性投影为 **OpenAPI 3.1** | **`AgentInterface`**<br>声明 `@skill(readonly=True\|False)` → 确定性投影为 **A2A Agent Card** |
| **内部主体（一等公民）** | **`Service`**<br>跨实体原子编排 `@op` + 只读派生 `@op(readonly=True)`；`public=True` 或继承 `ServiceInterface` 即对外公开（Gate 6 禁泄 `Entity`/`Ref[T]`） | **`Role`**<br>权限集合（`allowed_actions` / `can_delegate_to`）+ 自然语言 `@sop`；`public=True` 或继承 `AgentInterface` 即成为对外柜台岗位 |
| **强耦合状态真源** | **`Entity`**<br>主键、`Value`、`Ref[T]`、`rls_tag`、`masked`、状态机 `__transitions__`、单实体 `@action`、全局 `@invariant` | **（无第二套状态库）**<br>联结主体共享同一套 `Entity` 真源，自然语言文档同样建模为受治理 `Entity` |

* **第 6 个概念（联结主义异步载体 · A2A `Task`）**：**`WorkItem(Entity)`** —— 内置的异步协作任务信封（自带 `OPEN → IN_PROGRESS (claimed_by / release) → COMPLETED | REJECTED | CANCELLED` 状态机、`assignee_actor_id` 可选定向、`reply_role` 回执接收岗位、`__result_model__` 结构化回执表单与 `rls_scope` 租户隔离）。`WorkItem` 专供内部 `Role` 与外周 `AgentInterface` 之间协作，终态回执只允许内部 `Role` 消费；纯机器外部系统的异步调用与回调走 OpenAPI 3.1 标准的 **`ServiceOutbox` (`tx.emit_service_call`) + `@webhook`**。
* **四张原生交互卡片（`oo.card/v1`）**：
  * **Entity 卡片**（中枢符号·状态与对象动作）
  * **Service 卡片**（中枢符号·查询、表单与双哈希预演/回执）
  * **Role 卡片**（中枢联结·内部岗位工作台，绑定具体 `actor_id`，含待办收件箱、收到协作者回执、SOP 与授权实体/动作）
  * **Mailbox 卡片**（外周联结·`AgentInterface(organ)` 终端收件箱，绑定具体 `actor_id`，**严格对本体论无知**，只看 `WorkItem` 信封并按 `__result_model__` 填报回执；FDE 可基于同一份 `WorkItem` 契约无缝替换为飞书/钉钉/外勤 App 卡片）
* **运行态人员名录（`ActorDirectory` · PSM 基础设施）**：纯 PIM（`domain/`）只定义抽象岗位（`Role`）和自有外部终端（`AgentInterface(organ)`），不存具体人名；具体上岗员工/AI 实例由运行态 `ActorDirectory` 托管（Day 1 默认内置 `ontology_actors` 系统表，支持按姓名登记/启停、绑定 `rls_tags`、自动解析会话身份与派单下拉选项；Day 2 FDE 可通过 `runtime.bind_actor_directory(...)` 无缝接入企业飞书通讯录 / LDAP / Okta，`domain/` 一行不改）。
* **两种组合方式**：
  * **同域强耦合复用**：`Ontology("retail_o2c", extends=(o2c,))`（继承合并实体、服务、岗位与不变量，共享同一事务域）；
  * **跨域分形弱耦合**：A 本体通过 `public` / `implements` 暴露 `ServiceInterface` 或 `AgentInterface`，B 本体通过 `onto.use(...)` 消费，彼此黑盒隔离。

### 2.2 元模型关系图

```mermaid
flowchart LR
    subgraph EXT_IN["外部调用方（人类 / 外部系统 / 合作方本体）"]
        CALLER["零信任黑盒调用方"]
    end

    subgraph ONTO["一个自治本体 Ontology（强耦合事务边界）"]
        direction TB
        subgraph ACTORS["一等公民主体"]
            SVC["Service（符号主体 · @op）<br/>public / implements 对外公开"]
            ROLE["Role（联结主体 · @sop）<br/>public / implements 成为柜台"]
        end
        ENT[("Entity（强耦合唯一真源）<br/>字段 / Ref / FSM / @action / @invariant")]
        WI["WorkItem(Entity)<br/>正交异步交接载体"]
    end

    subgraph EXT_OUT["外部依赖契约（onto.use）"]
        SI["ServiceInterface<br/>（OpenAPI 3.1）"]
        AI["AgentInterface<br/>（A2A Agent Card）"]
    end

    CALLER -->|"公开 API"| SVC
    CALLER -->|"柜台对话"| ROLE
    ROLE -->|"受控 OSDK 调用"| SVC
    ROLE -->|"受控 OSDK 读写"| ENT
    SVC -->|"本地 ACID 读写"| ENT
    SVC -.->|"写入异步单"| WI
    ROLE -.->|"写入异步单"| WI
    WI ==>|"Post-Commit 推送"| ROLE
    WI ==>|"Post-Commit 推送"| SI
    WI ==>|"Post-Commit 推送"| AI
```

---

## 3. 总体两层架构：设计时 vs 运行时

从系统本质看，OpenOntology 只有**两层**：
1. **设计时（Design-time · 造“心”与“身”）**：拆分为**设计心灵**（Builder 纯 PIM 建模 + 脑内真 Agent 仿真）与**设计身体**（AI-FDE 装配持久化存储、外周适配器与物理证伪）；
2. **运行时（Runtime · 身心一体化的操作界面）**：心灵与身体合二为一成为运转中的 M0 本体世界，面向人类的操作界面**不再是传统硬编码 ERP/CRM 页面，而是 `Agent + 确定性卡片` 范式**（并同步经同一受控边界支持 AI 岗位自治与外部 HTTP/A2A 程序化接入）。

```mermaid
flowchart TB
    subgraph DESIGN["第一层：设计时（Design-time · 造心与造身）"]
        direction LR
        subgraph MIND["1. 设计心灵（Builder · oo-builder MCP）"]
            direction TB
            PIM["纯 PIM 领域模型（domain/*.py · 零 DB / 零 IO）<br/>Entity / Service / Role / ServiceInterface / AgentInterface / WorkItem"]
            PROJ["确定性门禁与人性化概览<br/>check_pim_gates · inspect_ontology<br/>服务边界图 / 纯领域图 / 中文泳道活动图"]
            BSIM["脑内真 Agent 自主仿真（run_brain_simulation）<br/>内部 Role 挂 OpenAI Agents SDK<br/>外部 Service/Agent 接口枚举正常/拒单/报错/超时矩阵"]
            PIM --> PROJ
            PIM --> BSIM
        end

        subgraph BODY["2. 设计身体（AI-FDE · oo-fde MCP）"]
            direction TB
            WIRE["Runtime 装配与外周接线（runtime/*_runtime.py）<br/>db_url 持久化 · ServiceAdapter · BidirectionalSyncAdapter<br/>统一 AgentAdapter · RuntimeGateway"]
            FALSIFY["物理接线证伪<br/>list_unbound_targets · verify_wiring<br/>verify_sync_adapter（防回声）· verify_push_flow · inspect_ledger"]
            WIRE --> FALSIFY
        end

        MIND ==>|"蓝图定稿（严禁改 domain/）"| BODY
    end

    subgraph RUN["第二层：运行时（Runtime · 身心一体化本体 + Agent+卡片操作界面）"]
        direction TB
        subgraph UI_LAYER["操作界面（Agent + 确定性卡片范式 · 替代传统 ERP/CRM UI）"]
            direction LR
            HUMAN_UI["人类上岗 / 访客界面<br/>DSH oo-m0 Preset（物理禁文件/Shell，免 /oo-run）<br/>自然语言 + oo.card/v1 三卡片（Role / Entity / Service 表单与 Diff）"]
            AI_ROLE["AI 岗位自治执行<br/>OpenAIAgentsRoleRunner<br/>oo_query_objects + 授权动作 + 只读服务"]
            EXT_HTTP["外部系统程序化接入<br/>python -m openontology.serve<br/>OpenAPI 3.1 / A2A Card"]
        end

        subgraph INTEGRATED["身心一体化 M0 本体世界（live 实盘 / sandbox 快照沙盘）"]
            direction LR
            OSDK_GW["唯一受控安全膜<br/>OSDK（Actor / RLS / 防脱敏侧信道）<br/>RuntimeGateway（公开面门禁 / 202 异步降级）"]
            CORE_ENG["治理内核（心灵在运转）<br/>OntologyRuntime · SQLAlchemy 2.0 Imperative Mapping<br/>SAVEPOINT dry_run 双哈希 · FSM & @invariant · 不可变 Ledger"]
            PERIPH["外周身体（身体在连接现实）<br/>Post-Commit 自动推送总线 · Clock<br/>持久化 data/brain.sqlite3 · 外周 Adapters（飞书 / ERP / 外部 Agent）"]
            OSDK_GW --> CORE_ENG
            CORE_ENG -->|"COMMIT 后零轮询推送"| PERIPH
            PERIPH -->|"回报经 OSDK 写回"| OSDK_GW
        end

        HUMAN_UI <-->|"oo-m0 MCP（10 工具 · 独立 Worker）"| OSDK_GW
        AI_ROLE <-->|"Actor 作用域 OSDK"| OSDK_GW
        EXT_HTTP <-->|"公开契约"| OSDK_GW
    end

    BODY ==>|"身心合体 · 交付上线"| INTEGRATED
```

### 3.1 设计时与运行时的核心模块映射

| 阶段 | 子域 | 核心代码模块 | 专属职责与硬边界 |
| :--- | :--- | :--- | :--- |
| **设计时 · 设计心灵** | Builder（大脑） | [dsl.py](file:///Users/guci/work/openontology_v2/openontology/dsl.py)、[errors.py](file:///Users/guci/work/openontology_v2/openontology/errors.py)、[brain_sim.py](file:///Users/guci/work/openontology_v2/openontology/runtime/brain_sim.py)、[builder_tools.py](file:///Users/guci/work/openontology_v2/openontology/mcp/builder_tools.py) | 只写 `<slug>/domain/` 与领域测试；零 SQLAlchemy/IO；通过确定性三视图对齐业务，并脱离物理世界用 `run_brain_simulation`（OpenAI Agents SDK + 外部枚举矩阵）验证 `@sop`、权限与不变量闭环。 |
| **设计时 · 设计身体** | AI-FDE（外周） | [adapters.py](file:///Users/guci/work/openontology_v2/openontology/runtime/adapters.py)、[gateway.py](file:///Users/guci/work/openontology_v2/openontology/runtime/gateway.py)、[fde_tools.py](file:///Users/guci/work/openontology_v2/openontology/mcp/fde_tools.py) | 只写 `<slug>/runtime/` 与接线测试；严禁改动 `domain/`；绑定持久化库、统一 `AgentAdapter`、`ServiceAdapter`、`BidirectionalSyncAdapter`（防回声）与 `RuntimeGateway`，并过全套接线证伪。 |
| **运行时 · 身心一体化内核** | M0 世界 | [engine.py](file:///Users/guci/work/openontology_v2/openontology/runtime/engine.py)、[orm_compiler.py](file:///Users/guci/work/openontology_v2/openontology/runtime/orm_compiler.py)、[osdk.py](file:///Users/guci/work/openontology_v2/openontology/runtime/osdk.py)、[query.py](file:///Users/guci/work/openontology_v2/openontology/runtime/query.py)、[clock.py](file:///Users/guci/work/openontology_v2/openontology/runtime/clock.py)、[serve.py](file:///Users/guci/work/openontology_v2/openontology/serve.py) | 动态装载纯 PIM 与身体适配器，提供 `live` 持久化落盘与 `sandbox` 在线快照沙盘；执行事务、FSM、`@invariant`、双哈希 `dry_run`、Post-Commit 自动推送与不可变审计账本。 |
| **运行时 · Agent+卡片操作界面** | M0 交互面 | [m0_tools.py](file:///Users/guci/work/openontology_v2/openontology/mcp/m0_tools.py)、[_m0_worker.py](file:///Users/guci/work/openontology_v2/openontology/mcp/_m0_worker.py)、[cards.py](file:///Users/guci/work/openontology_v2/openontology/mcp/cards.py)、[openai_agents.py](file:///Users/guci/work/openontology_v2/openontology/runtime/openai_agents.py)、[client.js](file:///Users/guci/work/openontology_v2/plugins/dsh-openontology-m0/lib/client.js)、[cordis.patch.yml](file:///Users/guci/work/openontology_v2/plugins/dsh-openontology-m0/cordis.patch.yml) | 用“自然语言 Agent + `oo.card/v1` 确定性三卡片”替代传统 UI；物理隔离零文件/零 Shell，既服务人类操作员与外部访客（`surface="public"`），也支持 AI 岗位直接上岗。 |

### 3.2 三层验证体系（设计时脑内仿真 / 设计时物理证伪 / 运行时沙盘 What-If）

* **设计时 · 设计心灵的“脑内仿真”（`oo-builder` · 零需 `runtime/`）**：脱离物理世界、基于空库或种子数据做推演——`simulate_scenario` 做确定性动作回放，`run_brain_simulation` 给内部 `Role` 挂真 `OpenAIAgentsRoleRunner`、对外部 `ServiceInterface`/`AgentInterface` 枚举正常/拒单/报错/超时矩阵，在写任何一行适配器前暴露 `@sop`、权限与异常补偿漏洞。
* **设计时 · 设计身体的“物理证伪”（`oo-fde`）**：身体接上外部系统后，用 `verify_wiring`、`verify_sync_adapter`（防回声）、`verify_push_flow`、`inspect_ledger` 验证真实映射与 Post-Commit 推送。
* **运行时 · 真实数据快照的“沙盘 What-If 推演”（`oo-m0` `mode="sandbox"`）**：基于真实生产库 `data/brain.sqlite3` 的在线快照副本（真库 SHA-256 零变化），支持单步 `dry_run_action`、推进 `advance_clock` 演练未来账期，以及 `world_ops(op="simulate_what_if")` 在真实存量数据上跑多分支 Agent What-If 推演；**且内核在 `sandbox` 模式下自动启用 `SandboxAdapterGuard` 外周写熔断**（允许只读查询，所有外发写副作用一律硬拦截并记录到 `world_ops(op="sandbox_intercepts")`，绝不向真实飞书或老 ERP 发射假消息）。

---

## 4. 纵深安全膜与系统不变量

OpenOntology 不依赖“模型自觉遵守提示词”，所有安全与一致性约束全部由确定性代码强制执行：

| 防线层级 | 机制与错误码 | 保护目标 |
| :--- | :--- | :--- |
| **1. PIM 纯净度门禁** | AST 扫描 + 干净子进程导入检查（`Gate1_PIM_Purity` / `Gate1_Runtime_Leak`） | 防止业务规则被 SQLAlchemy、HTTP 客户端或具体云厂商 SDK 污染 |
| **2. 防脱敏侧信道** | 禁止对 `masked=True` 字段建索引（`MASKED_FIELD_INDEXED`），查询期禁止按脱敏字段 `where` / `order_by` / `aggregate` | 防止通过过滤、排序或聚合反推手机号/身份证/成本等敏感明文 |
| **3. 公开契约防泄漏** | Gate 6 编译期校验 `public=True` `Service` 完整实现接口签名且入参/出参零 `Entity`/`Ref[T]`；`surface="public"` 物理禁 `query_objects`（`PUBLIC_SURFACE_ENTITY_FORBIDDEN`） | 防止内部数据模型击穿对外边界 |
| **4. 全链路租户 RLS 隔离与 IAM 提权封锁** | 查询自动下推 `rls_tags`（含 `read_sql` 自动注入 RLS 子查询与系统表拦截）；非管理员严禁 `rls_tags="*"`；HTTP 网关零信任客户端 `X-RLS-*` 头；`ActorDirectory` 写操作（`register_actor`/`update_actor`/`disable_actor`/`enable_actor`）严限 `admin`/`system`；Fail-Closed RBAC 默认拒绝未授权 `@action` 与无目标 `WorkItem` | 杜绝横向越权、自提权与审计信息泄漏 |
| **5. 双哈希防篡改与 TOCTOU** | `dry_run_action` 签发 `params_hash` + `diff_hash`；`invoke_action` 校验入参未篡改（`PARAMS_HASH_MISMATCH`）且提交前底层状态未并发漂移（`STATE_DRIFT_SINCE_DRY_RUN`） | 保护人类“所见 Diff 即所提交”，消除高风险并发竞态 |
| **6. 实盘/沙盘隔离与外周写熔断** | `sandbox` 模式经 SQLite 在线备份 API 复制真库（真库 SHA-256 零变化）并**自动开启 `SandboxAdapterGuard` 内核级外周写熔断**（拦下所有外发写 `WorkItem` 与同步外部写并记入 `sandbox_intercepts`）；`live` 模式物理禁止 `advance_clock`（`LIVE_CLOCK_ADVANCE_FORBIDDEN`）与 `simulate_what_if`（`LIVE_WHAT_IF_FORBIDDEN`） | 保证沙盘演练与 What-If 推演既零污染真库，也绝不误触发真实飞书/ERP 写操作 |
| **7. 宿主机工具物理隔离与账本不可篡改** | 生产 `oo-m0` MCP 支持 `OO_M0_LOCKED_ACTOR` 全属性硬锁（含持久化重放校验）；`ontology_ledger` 同时受 DB 防 `DELETE` 与防 `UPDATE` 双触发器保护；入站 `WorkItem` 文本经 `<untrusted_inbound_data>` 边界包裹 | 防止 Prompt Injection、会话越狱、绕过本体操作宿主机与审计篡改 |

---

## 5. M0 人机交互架构（Agent + 确定性卡片范式）

OpenOntology 用“**自然语言 + 确定性结构化卡片**”替代传统重型 ERP/CRM 前端页面，兼顾自然语言灵活性与符号主义精确表达：

1. **三张核心业务卡片（`oo.card/v1` · [cards.py](file:///Users/guci/work/openontology_v2/openontology/mcp/cards.py)）**：
   * **`Role` 卡片**：人类上岗工作台（身份、`RLS` 标签、`OPEN` + `IN_PROGRESS` 待办收件箱、`@sop` 与带内联参数表单的授权快捷能力）；
   * **`Entity` 卡片**：对象详情（FSM 状态轨、`🔒 masked` 脱敏、`Ref[T]` 关联跳转、FSM 过滤后的可用动作与红框危险按钮）/ 表格视图 / 聚合 KPI 视图；
   * **`Service` 卡片**：可编辑参数表单（`phase="form"` 与 `✎ 修改参数重调`）、只读结果、沙盘 Diff 预览（红删绿增 + 双哈希确认按钮）、提交回执与规则拦截卡（含不可抵赖 `run_id`）。
2. **零侵入浏览器渲染与交互回传（[client.js](file:///Users/guci/work/openontology_v2/plugins/dsh-openontology-m0/lib/client.js)）**：
   * 纯原生 Vanilla JS + `MutationObserver` + `textContent`（零框架构建依赖、天然防 XSS），自动替换对话中的 ` ```oo-card ` 代码块并隐藏外层代码块工具栏，保留 `卡片 / JSON` 一键切换；
   * 点击按钮或提交表单时，通过合成 `ClipboardEvent("paste")` 写入 DSH 的 Lexical 富文本输入框：普通查询与已核对 Diff 的确认自动派发 `Enter` 提交（带 1.5s 防双击去重）；标记 `requires_confirm: true` 的高危/需补原因动作仅填草稿，交由人类补充确认。
3. **免 `/oo-run` 开箱即用（[cordis.patch.yml](file:///Users/guci/work/openontology_v2/plugins/dsh-openontology-m0/cordis.patch.yml)）**：
   * DSH 新建会话切至 `oo-m0` Preset 即可直接用自然语言开办业务，物理隔离与全套 M0 规程已内置在 Preset 人设中。

---

## 6. 代码仓库结构索引

```text
openontology_v2/
├── openontology/                        # M2 核心框架包
│   ├── dsl.py                           # 设计心灵：纯 PIM DSL、门禁校验与确定性投影（OpenAPI/A2A/MCP/Mermaid）
│   ├── errors.py                        # 统一受控错误体系（InvariantError / GovernanceViolationError 等）
│   ├── serve.py                         # 零依赖 stdlib HTTP / OpenAPI / A2A 对外网关 CLI
│   ├── runtime/                         # 设计身体 + 身心一体化运行时内核 & 脑内仿真
│   │   ├── engine.py                    # OntologyRuntime、事务与 SAVEPOINT dry_run、账本、Post-Commit 推送
│   │   ├── orm_compiler.py              # PIM -> SQLAlchemy 2.0 Imperative Mapping 动态编译器
│   │   ├── osdk.py                      # OSDK 受控编程客户端（ObjectSet / ObjectProxy / actions / services / work_items）
│   │   ├── query.py                     # 受控查询编译器（RLS 下推、脱敏防侧信道、聚合）
│   │   ├── gateway.py                   # RuntimeGateway（对外公开面门禁、拒 "*" RLS 与同步超时降级 202）
│   │   ├── directory.py                 # ActorDirectory 运行态人员名录（admin/system 独占写 IAM）
│   │   ├── loader.py                    # Runtime 模块隔离装载器（供 serve.py 与 mcp Worker 共享）
│   │   ├── clock.py                     # 虚拟/实盘统一时钟与定时任务调度
│   │   ├── runner.py                    # 通用 RoleRunner 与 @sop System Prompt 构造器
│   │   ├── openai_agents.py             # OpenAI Agents SDK 岗位执行器（含受控 oo_query_objects 与异步执行）
│   │   ├── brain_sim.py                 # Pure-PIM BrainSimulator（真 Agent 内部 Role + 外部枚举矩阵）
│   │   └── adapters.py                  # ServiceAdapter / BidirectionalSyncAdapter / 统一 AgentAdapter（含旧别名）
│   └── mcp/                             # 设计时（builder/fde）与运行时（m0）三套无头 MCP 服务
│       ├── protocol.py                  # JSON-RPC 2.0 stdio MCP 框架（含异常/批处理边界保护）
│       ├── _isolated.py                 # 干净子进程工具执行隔离器
│       ├── builder_tools.py             # oo-builder MCP（6 工具，含 run_brain_simulation）
│       ├── fde_tools.py                 # oo-fde MCP（5 工具）
│       ├── m0_tools.py                  # oo-m0 MCP（10 工具，含 open_m0_workbench / list_active_sessions）
│       ├── _m0_worker.py                # 独立持久化 M0 会话 Worker（live/sandbox + public/role/mailbox 三面）
│       ├── cards.py                     # RFC-0003 oo.card/v1 四卡片确定性构建器（Role / Entity / Service / Mailbox）
│       └── assets/m0_cards_app.html     # Antigravity 原生 MCP Apps 四卡片交互式前端单文件产物
├── plugins/antigravity-openontology/    # Antigravity 插件（四卡片源码 + UI 单测 + oo-* 技能）
├── skills/                              # Builder / AI-FDE / M0 Run / Team 技能镜像
├── docs/                                # 架构文档、RFC 与使用手册
│   ├── architecture.md                  # 本文档（v4 总体架构权威总览）
│   ├── user_manual.md                   # Builder / AI-FDE / M0 Run 实战使用手册
│   ├── rfc_m2_v4_clean_metamodel.md     # RFC-0002：v4 极简元模型规范
│   ├── rfc_m0_dsh_card_protocol.md      # RFC-0003：DSH 三卡片协议规范
│   ├── rfc_m2_pim_purity_and_scale.md   # RFC-0004：PIM 业务纯洁性归位、受控语义原型与认知分治设计
│   └── correctness_assurance_methodology.md # 神经-符号软件正确性保证方法论
├── examples/                            # 官方参考本体（hello_world / facility / o2c / retail_o2c / clinical_rx / freight）
└── tests/                               # 确定性 TDD 回归测试套件（含对抗回归、脑内仿真、卡片协议）
```
