# OpenOntology v4 总体架构文档（Architecture Constitution）

> **定位**：第一性原理驱动的**神经-符号双核世界模型（Neuro-Symbolic World Model）**平台内核、分形多世界运行态与虚拟社会基础设施。  
> **单一事实源声明**：本文档为 OpenOntology v4 唯一权威总体架构总览（根目录 [architecture.md](../architecture.md) 仅作索引跳转）；细部协议与实现规程见第 6 节各 RFC 与手册。  
> **演进基线**：已整合 RFC-0002（极简元模型）、RFC-0003（四卡片协议）、RFC-0004（PIM 纯洁性与 PSM 透明）、RFC-0005（自动化蒸馏）、RFC-0006–0008（联邦协议、制度章程与自然人宏观实验室）、RFC-0010（分形 `WorldInstance` 三接口与虚拟社会宿主）、RFC-0012（对外柜台与自然人私聊协议）、RFC-0013（神经-符号组织运行态完备性：多模态感知、`WorkItemGroup` 持久化并发栅栏与 A2A+MCP/REST `RoleLease` 自治主体入驻）及 RFC-0014（企业双态记忆内核：内置 `KnowledgeDoc` 活态规范库、`EpisodeCase` 情景判例库、Pre-Filter 权限膜与零磁盘 OSDK/工作台渐进投喂）。RFC-0011（统一 `Contract`/`@fn`）目前处于 Draft 草案状态，未并入现行基线。

---

## 1. 第一性原理与七条架构宪法

OpenOntology 解决的核心问题是：**如何让概率性的 AI（联结主义）与确定性的业务规则、物理守恒及数据主权（符号主义）在企业级生产与跨组织虚拟社会中安全、可审计、可组合地协同运转。**

全系统受以下 **7 条不可违背的架构宪法**约束：

1. **强耦合共享状态 vs 弱耦合分形协作**
   - **世界内部（强耦合）**：共享同一份事务性状态真源（`Entity`），受本地 ACID 事务、状态机（FSM）与全局不变量（`@invariant`）硬保护。
   - **跨世界边界（弱耦合）**：不共享内部状态，统一把企业、机构、自然人、外部系统、独立 Agent 与程序对象抽象为同构的 **`WorldInstance`**，经显式契约（服务接口 / 事件接口 / 对话柜台）跨边界协作。
2. **因果律 × 意志律并存，符号与联结对称**
   - **因果律（符号主义）**：`Entity`、`Service`、`@invariant` 与 L0 物理守恒律确保“算不错、绕不过、账守恒”。
   - **意志律（联结主义）**：`Role` 携带 `@sop` 岗位规程与可选 `@objective` 目标函数（如自然人跨期效用与生存底线），驱动带目标的自主权衡。
   - **对外交互双面分离（RFC-0012）**：操作确定性表单按钮属于与 `public Service` 的**符号主义交互**；与企业柜员或自然人本人多轮聊天属于与 `public Role`（`Provides: AgentInterface`）的**联结主义交互**，严禁将内部私有动作借 `public Role` 拍平为匿名按钮。
3. **间接操控与物理工具隔离（绝不靠 Prompt 软约束）**
   - 无论由 AI 上岗的自主岗位还是面向人类的双端工作台，**物理上只能通过受控边界（OSDK / `RuntimeGateway` / 受控 MCP）间接操作世界**，严禁直连底层数据库、读写业务源码或绕过规则写库；生产态工作台物理禁用宿主机文件系统与 Shell。
4. **大脑零事务内网络 IO、零轮询、零 Overlay 镜像表，且符号/联结异步正交**
   - `OntologyRuntime`（大脑）仅执行纯本地计算与本地关系库事务。
   - **符号主义异步**：事务内 `tx.emit_service_call(...)` 写入内部 `ontology_outbox`，`COMMIT` 后由发件箱可靠外发；外部回调经公开 `Service` 上的 `@webhook`（自动幂等去重）进入；机器重试耗尽进死信时可生成 `WorkItem` 告警交内部 `Role` 介入。
   - **联结主义异步**：`WorkItem(Entity)` 纯粹承载内部 `Role` 与外部终端/协作者之间的异步任务交接（`OPEN → IN_PROGRESS → COMPLETED | REJECTED | CANCELLED`），支持 `claimed_by` 认领锁、`__result_model__` 结构化回执与 `rls_scope` 租户隔离。
5. **单一事实真源与确定性投影（零幻觉 UI 与蓝图）**
   - 纯 Python PIM 代码（`domain/`）是唯一业务真源；OpenAPI 3.1（含 `webhooks`）、A2A Agent Card、MCP Tools、确定性 Mermaid 业务视图（业务流程 / 领域关系 / 外部边界 / 关键主路径）以及 M0 **四卡片（`oo.card/v1`：Role / Entity / Service / Mailbox）** 全部由内核确定性投影生成。
6. **PSM 透明原则（对纯 PIM 与一线业务员完全隐形的基础设施抽象）**
   - **核心公理**：PSM（持久化存储、遗留系统双向镜像、Crosswalk 映射、发件箱队列、沙盘熔断器与网络适配）是系统的“发动机与内存”，**必须对纯 PIM 领域模型与日常 M0 业务操作员保持 100% 透明不可见**。业务员只看到纯粹业务对象与真实商业承诺；遗留软件的影子主键、同步版本与后台镜像指令严禁侵入 PIM 字段或常规业务卡片。
   - **唯二开盖边界**：① **AI-FDE / 运维诊断与波普尔物理证伪**（`openontology_fde` 检查 `Crosswalk`、`ontology_outbox` 与外部写足迹 `ΔS_ext`）；② **不可自愈故障亮红灯**（死信告警）。
   - **战略演进前提**：PSM 透明是底层演进多源主数据同一性算法与数据主权平滑迁移的前提。
7. **M1 × M2 严格认知隔离与零行业硬编码**
   - **M2 平台底座**（`openontology/` 与双端 UI 源码）100% 领域无关，严禁夹带具体行业实体名、ERP 厂商标识或业务特判；**M1 业务本体**（`domain/` 纯心灵 + `runtime/` 身体装配）与 M2 物理分仓/分角色研发，由六大自动化架构边界门禁持续锁定。

---

## 2. M2 分形同构元模型（RFC-0002 + RFC-0010 + RFC-0012）

### 2.1 统一递归主体：`WorldInstance` 三接口模型

OpenOntology v4 将一切可分解、可组合的自治主体——企业本体实例、池化逻辑自然人、制度机构、人类终端、AI Agent、外部系统与程序对象——统一建模为分形同构的 **`WorldInstance`**（由 `WorldRef` / `world://<ontology>/<instance_id>` 唯一寻址，见 [world.py](file:///Users/guci/work/openontology_v2/openontology/world.py)），每个实例拥有清晰的三向边界：

| 接口方向 | 语义与耦合度 | 符号主义（确定性） | 联结主义（自主决策） |
| :--- | :--- | :--- | :--- |
| **对上 `Provides`** | 向外部世界暴露能力（跨边界弱耦合，零共享状态） | `ServiceInterface`（由 `public Service` 实现）<br/>`EventInterface` 发布端（领域事件） | `AgentInterface`（由 `public Role` 承接，对外柜台与自然人私聊窗口） |
| **对下 `Requires`** | 消费外部世界能力（跨边界弱耦合，零共享状态） | `service` 槽位（`ServiceInterface`）<br/>`event` 槽位（`EventInterface` 订阅） | `agent` 槽位（外部黑盒 `AgentInterface` 协作者） |
| **对内 `Inward`** | 外部主体进驻本世界内部履职（同主权边界、共享状态） | 本地确定性 `Service` 编排与计算 | `role` 槽位（进驻内部 `Role` 岗位，操作受控 OSDK）<br/>`organ` 槽位（自有内部终端，经 `Mailbox` 卡片收发 `WorkItem`） |

* **两种组合方式**：
  1. **同事务域强耦合复用**：`Ontology("retail_o2c", extends=(std_order_to_cash, std_inventory_ledger))` —— 合并实体、服务、岗位与不变量，共享本地 ACID 事务（虚拟社会注册表支持勾选 1～N 个本体在线组合校验与实例化）；
  2. **跨主权域弱耦合绑定**：经 `WorldBinding`（[bindings.py](file:///Users/guci/work/openontology_v2/openontology/runtime/bindings.py)）将主体 B 挂载至主体 A 的对内或对下槽位，全链路受**权威吊销表（CRL）零窗口期即时阻断**保护——例如自然人在自己世界点击「辞职」后，同步写入 CRL，原雇主企业内的该员工权限（含该企业柜台接待权）在下一毫秒即被 `BINDING_REVOKED` 硬拦，绝不依赖雇主异步同步。

### 2.2 自治本体内部的 6 个正交概念

在一个本体内部（纯 PIM 层 [dsl.py](file:///Users/guci/work/openontology_v2/openontology/dsl.py)），领域模型由 **6 个正交概念**构成：

| 概念 | 范式 / 角色 | 核心声明能力 |
| :--- | :--- | :--- |
| **`Entity`** | 强耦合状态真源 | 主键、`Value` 值对象、`Ref[T]` 引用、语义原型 `archetype`（`party`/`asset`/`spec`/`policy`）、行级隔离 `rls_tag`、脱敏 `masked`、状态机 `__transitions__`、单实体 `@action`、全局 `@invariant` |
| **`Service`** | 内部符号主体 | 跨实体原子编排 `@op`、只读派生 `@op(readonly=True)`（`ReadContext` 零账本）、工作台显式派生 KPI `@op(readonly=True, kpi=True, kpi_unit=..., kpi_entity=...)`（编译期强守 `KPI_MUST_BE_READONLY` / `KPI_MUST_BE_ZERO_ARG` / `KPI_FORBIDDEN_ON_EXTERNAL_INTERFACE`）、`@webhook` 幂等回调；`public=True` 或继承 `ServiceInterface` 即成为对外公开自助服务（编译期禁止入参/出参泄露内部 `Entity`/`Ref[T]`） |
| **`Role`** | 内部联结主体 | `allowed_actions` / `can_delegate_to` 权限视野、`@sop` 岗位规程、可选 `@objective` 意志律目标函数（[objectives.py](file:///Users/guci/work/openontology_v2/openontology/objectives.py)）；`public=True` 或继承 `AgentInterface` 即对外暴露为可多轮对话的柜台或私聊窗口 |
| **`ServiceInterface`** | 弱耦合符号契约 | 确定性 `@op` / `@webhook` 契约，投影为 OpenAPI 3.1 |
| **`AgentInterface`** | 弱耦合联结契约 | 自主 `@skill` 契约，投影为 A2A Agent Card |
| **`WorkItem(Entity)`** & **`WorkItemGroup(Entity)`** | 联结主义异步信封与并行汇合栅栏 | 内置异步任务实体与并发栅栏实体，负责 `Role` 间与 `Role ↔ AgentInterface` 派单、认领锁、结构化回执（`__result_model__`）、租户隔离，以及 `ALL` / `QUORUM` / `FIRST_SUCCESS` 持久化扇出汇合与超时封口（RFC-0013） |

### 2.3 对外柜台与自然人私聊双上下文隔离（RFC-0012）

```mermaid
flowchart LR
    CALLER["外部访客 / 朋友"]
    CALLER -->|"符号主义：填写自助表单"| PUB_SVC["企业公开服务 (public Service)<br/>RuntimeGateway · 仅基础类型/Value"]
    CALLER -->|"联结主义：联系银行柜台"| BANK_CHAT["银行对外柜台 (public Role)<br/>银行上下文 · 银行 OSDK 与账本"]
    CALLER -->|"联结主义：朋友发私聊"| NP_CHAT["自然人私聊 (PersonalReceptionRole)<br/>自然人上下文 · 默认 AI 代理 · 零资产泄露"]

    ZHANG["同一自然人主体<br/>world://std_natural_person/P-ZHANG"]
    ZHANG -. "受聘进驻 (受 CRL 实时门控)" .-> BANK_CHAT
    ZHANG -. "本人自主管理 (可切 AI/人工)" .-> NP_CHAT
```

* 每个对话线程（`ontology_counter_threads` / `ontology_counter_turns` / `ontology_counter_settings`）持久化在**目标世界自身的 SQLite 库**内，天然隔离；
* 对外柜台支持 **AI 接待 ⇄ 人工接管**热切换（含总控台对话详情页内联 `counter_set_mode`），同一自然人既可在雇主企业担任柜员（遵循雇主 SOP、受雇主 CRL 管控），也可拥有独立的个人私聊窗口（`PersonalReceptionRole`，默认 AI 代理，工具集硬锁为无参 `get_public_profile`，物理隔离个人存款、持股与借贷隐私）；
* **主体间零知识自然语言洽谈桥（[inter_world_chat.py](file:///Users/guci/work/openontology_v2/openontology/runtime/inter_world_chat.py)）**：`run_agent_to_counter_negotiation` 支持两套 Schema 完全异构的世界模型由「买方内部岗位 Agent（仅持自身 OSDK 工具 + `send_message_to_counter` / `finish_negotiation`）↔ 卖方 `public Role` 柜台」纯自然语言多轮议价，各自内核硬守预算/库存红线，结单后自动将终态（`AGREED`/`REJECTED`）与剥离 Markdown 的脱敏摘要同步至共享中继 `relay_counter_threads`，且保留已达成线程补发续聊与随时人工接管能力。

---

## 3. 虚拟社会、标准母体库与联邦制度层

OpenOntology v4 已从“单企业本体”演进为可承载多企业、多机构与千万自然人零知识协同的**虚拟社会底座**：

1. **虚拟社会宿主（`WorldSociety` · [society.py](file:///Users/guci/work/openontology_v2/openontology/runtime/society.py)）**：
   - 统一维护共享中继库 `relay.sqlite3`（[relay.py](file:///Users/guci/work/openontology_v2/openontology/runtime/relay.py)：世界名录 `relay_worlds`、跨世界绑定、权威吊销表 CRL、3-way 幂等消息清算 `relay_messages`、跨世界洽谈脱敏索引 `relay_counter_threads` 与事件流）以及各世界实例独立的目录 `worlds/<instance_id>/`。
   - 统一 **`OntologyRegistry`** 自动扫描标准母体库与工作区领域模型（优先识别顶层复合本体），支持在工作台可视化勾选 1～N 个本体蓝图组合校验后一键实例化，并支持受控注销删除 `delete_world` / `delete_society_world`（删盘前先关闭活跃 Worker 与柜台进程、对世界及全部池化主体执行零窗口 CRL 吊销，并经路径穿越守卫清理目录以便原地重建）。
   - **零隐私窥探的社会级宏观视图**：`WorldSociety.overview()` 仅聚合 `society.json` 与联邦中继脱敏元数据（绝不读取任何单体世界私有业务表），对外提供 4 张通用 `macro_kpis`、脱敏 `clearing_flows`（按清算信封 `flow_direction="push"|"pull"` 表达净流向 `payer → payee`，其余 `payload_json` 私密字段彻底剥离）与 `negotiation_threads`。
   - **池化主权承载（`PooledWorldRuntime`）**：物理上一个自然人世界库即可承载海量逻辑自然人（每人对应独立 `world://std_natural_person/<person_id>` 与 `rls_tags={"person_id": ...}`），对外名录严格仅同步非敏感公开名片，绝不泄露资产负债表。
2. **三层标准母体库（`openontology_stdlib/`，现内置 22 个纯 PIM 标准包）**：
   - **L0 物理守恒与语义原型**：[primitives.py](file:///Users/guci/work/openontology_v2/openontology/primitives.py)、[stereotypes.py](file:///Users/guci/work/openontology_v2/openontology/stereotypes.py)（区分物理实体同一性与柏拉图理念分类，并承载 `kpi=True` 编译期校验）、[protocols.py](file:///Users/guci/work/openontology_v2/openontology/protocols.py)（标准跨界协议）；
   - **L1 通用商业与主权主体包（20 个，位于 `openontology_stdlib/l1/`）**：含主权自然人（`natural_person`，带个人复式资产负债表、跨世界上岗与意志律效用函数）、总账、订单履约、采购付款、库存台账、生产制造、薪酬考勤、清算银行与信贷银行、资本形成与股权交易所、居民部门、财政国库、公共品与监管稽查等；
   - **L2 特定辖区合规包（2 个，位于 `openontology_stdlib/l2/`）**：如中国数电票（`cn_vat_invoicing`）与电子会计档案（`cn_e_archive`）。
3. **跨组织联邦协议与制度内核（`openontology/federation/`）**：
   - 提供进程内与 HMAC 签名 HTTP 双向联邦总线（`bus.py`、`http_transport.py`）、SemVer 协议包版本与破坏性变更门禁（`contracts.py`、`registry.py`、`standard_packs.py`）、主数据同一性对齐（`entity_alignment.py`）、L0 物理守恒校验（`physics.py`）、声明式制度章程 `SocietyCharter`（`charter.py`）以及多账期宏观反事实仿真与双目标梯度评估（`market.py`、`society.py`、`gradient.py`）。

---

## 4. 两层工程全景：设计时 vs 运行时

```mermaid
flowchart TB
    subgraph DESIGN["第一层：设计时（造心 / 造身 / 蒸馏）"]
        direction LR
        BUILDER["设计心灵 · Builder<br/>openontology_builder MCP<br/>纯 PIM + 门禁 + 脑内仿真"]
        FDE["设计身体 · AI-FDE<br/>openontology_fde MCP<br/>Adapters + SyncRule + 波普尔差分证伪"]
        DISTILL["行业蒸馏工厂<br/>openontology/distill/<br/>四通道探针 + 黑盒验收闭环"]
        BUILDER -->|"蓝图定稿（严禁改 domain/）"| FDE
        DISTILL -. "自动产出纯 PIM 与运行态" .-> BUILDER
    end

    subgraph RUNTIME["第二层：运行时（身心一体化世界 + 双端原生工作台）"]
        direction TB
        subgraph UI["双端同源工作台（Antigravity MCP Apps × DSH 右侧边栏）"]
            direction LR
            SHARED_UI["唯一前端源码 ui/src/<br/>四卡片 + 虚拟社会总控台 + 身份切换器<br/>槽位绑定面板 + 对话柜台与接待队列"]
            AGY["Antigravity 产物<br/>m0_cards_app.html"]
            DSH["DSH 侧栏插件<br/>dsh-openontology-m0/lib/client.js"]
            SHARED_UI --> AGY
            SHARED_UI --> DSH
        end

        subgraph KERNEL["M0 运行态与跨世界内核（live 实盘 / sandbox 熔断沙盘）"]
            direction LR
            MCP_M0["openontology_m0 MCP<br/>隔离 Worker 子进程 · 双向 focus_seq<br/>生产硬锁 OO_M0_LOCKED_ACTOR"]
            ENG["OntologyRuntime + OSDK + Gateway<br/>SQLAlchemy 2.0 · SAVEPOINT 双哈希<br/>ActorDirectory · Clock · 不可变 Ledger"]
            CHAT_SOC["CounterChatManager + WorldSociety<br/>SQLiteFederationRelay · 权威 CRL<br/>SandboxAdapterGuard 外周写熔断"]
            MCP_M0 --> ENG
            ENG <--> CHAT_SOC
        end

        AGY <-->|"MCP Apps 桥接"| MCP_M0
        DSH <-->|"直调 /api/oo-m0/call-tool"| MCP_M0
        EXT["外部 HTTP / OpenAPI / A2A<br/>python -m openontology.serve"] <--> ENG
    end

    FDE ==>|"身心合体交付"| KERNEL
```

### 4.1 设计时三类工作流与平台底座角色

* **Builder（设计心灵 · [builder_tools.py](file:///Users/guci/work/openontology_v2/openontology/mcp/builder_tools.py)）**：只写纯 PIM `domain/`，经 `check_pim_gates`、确定性 Mermaid 多视图与 `run_brain_simulation`（真 Agent 跑内部岗位 + 外部异常矩阵枚举）验真。
* **AI-FDE（设计身体 · [fde_tools.py](file:///Users/guci/work/openontology_v2/openontology/mcp/fde_tools.py)）**：只写 `runtime/`，装配持久化库、外部 `ServiceAdapter`/`AgentAdapter`、`BidirectionalSyncAdapter`（防回声 `Crosswalk` + `LastSyncedShadow`）、声明式单向同步规则（[sync_rules.py](file:///Users/guci/work/openontology_v2/openontology/runtime/sync_rules.py)）与 `RuntimeGateway`，并经 `verify_differential_falsification`（[falsifier.py](file:///Users/guci/work/openontology_v2/openontology/runtime/falsifier.py) 波普尔外部同态差分与物理写足迹 `ΔS_ext`）证伪。
* **自动化蒸馏工厂（[openontology/distill/](file:///Users/guci/work/openontology_v2/openontology/distill)）**：将行业先验蒸馏为规范纯 PIM 蓝图，配合四通道对抗探针与黑盒浏览器验收收敛。
* **M2 平台底座工程师（`oo-m2`）**：仅在内核仓自举或显式授权下专责通用底座与双端 UI 修复，严禁触碰具体业务本体目录。

### 4.2 双端同源工作台与运行态执行器

* **双端唯一前端源头**：[plugins/antigravity-openontology/ui/src/](file:///Users/guci/work/openontology_v2/plugins/antigravity-openontology/ui/src)（`renderer.js`、`workbench_dashboard.js`、`switcher.js`、`society_panel.js`、`bindings_panel.js`、`counter_chat.js`、`focus_sync.js`、`formatters.js`、`styles.css`）同步编译为 Antigravity 单文件 MCP App（[m0_cards_app.html](file:///Users/guci/work/openontology_v2/openontology/mcp/assets/m0_cards_app.html)）与 DSH 原生右侧边栏插件（[plugins/dsh-openontology-m0/lib/client.js](file:///Users/guci/work/openontology_v2/plugins/dsh-openontology-m0/lib/client.js)），由零 LLM 真实 Chromium 多场景 UI 硬预言机 [verify_m2_ui_oracles.py](file:///Users/guci/work/openontology_v2/scripts/verify_m2_ui_oracles.py) 守护 1440px/440px/360px 布局与 WCAG 对比度。
* **核心交互能力**：
  - **情景驱动工作台与四张业务卡片**：由 [_workbench_dashboard.py](file:///Users/guci/work/openontology_v2/openontology/mcp/_workbench_dashboard.py) 元模型派生左侧 `Entity.kind` 分组导航、首次启用引导卡 / 显式或台账派生 KPI 指标带、中央活态队列 + Action-in-Row 与折叠 `? 岗位指引` 抽屉，贯穿 `Role` / `Entity` / `Service` / `Mailbox` 四卡片；支持沙盘一键 `reset_sandbox` 恢复最新正式库快照；
  - **虚拟社会总控台**：冷启动空库直达社会总控台，支持 4 栏宏观 KPI 带、主体名录浏览、多本体组合实例化、两步确认永久注销世界、全社会绑定与 CRL 撤权审计、「💬 主体间洽谈实录」旁观/内联接管与「💱 跨世界清算与协同流水」；`--society-only` 外壳顶栏提供无 `session_id` 的一键返回总控台入口，消除受限 `mailbox`/`public` 卡片死胡同；
  - **双模身份切换器**：`directory` 演练模式支持多世界/多身份/沙盘切换与槽位绑定管理；`production` 模式严格锁定真实员工授权身份，零越权目录暴露；
  - **双向焦点同步与脏表单保护**：`focus_seq` 保障对话侧与工作台卡片实时对齐且绝不静默冲掉用户正在填写的表单。
* **AI 岗位执行器现状（诚实说明）**：内核当前按场景并存三条 OpenAI 兼容 Tool-Calling 路径——① 内部岗位自主派单（`rt.bind_role`）默认走官方 `openai-agents` SDK（[openai_agents.py](file:///Users/guci/work/openontology_v2/openontology/runtime/openai_agents.py)）；② 对外柜台与自然人私聊（[counter_chat.py](file:///Users/guci/work/openontology_v2/openontology/runtime/counter_chat.py)）直接用官方 `openai` 同步客户端以支撑 SQLite 对话持久化、回执提取与 AI⇄真人无缝接管；③ 宏观高频仿真（[person_pool.py](file:///Users/guci/work/openontology_v2/openontology_stdlib/person_pool.py)）采用轻量直连 HTTP `/chat/completions`。后续演进计划将三者收口为统一可插拔执行接口。

---

## 5. 纵深安全膜与自动化六大架构边界门禁

### 5.1 运行时确定性安全膜

* **防脱敏侧信道（[security.py](file:///Users/guci/work/openontology_v2/openontology/runtime/security.py)）**：`masked=True` 字段禁止建索引，查询期结构化拦截 `where`/`order_by`/`aggregate` 侧信道与异常信息脱敏。
* **全链路 RLS 与零窗口 CRL**：查询与只读服务自动下推 `rls_tags`；禁止非管理员使用通配符 `rls_tags="*"`；每次 OSDK/柜台接待/工作台调用实时校验 `enforce_runtime_caller_access` 与权威 CRL。
* **双哈希 TOCTOU 锁与不可篡改账本**：`dry_run_action` 签发 `params_hash` + `diff_hash`，提交前强校验入参未改且状态未漂移；`ontology_ledger` 挂载数据库防 `DELETE`/`UPDATE` 双触发器。
* **沙盘在线快照与外周写熔断**：`sandbox` 经 SQLite 在线备份零污染真库，并由内核自动挂载 `SandboxAdapterGuard` 拦截所有外发写操作记入 `sandbox_intercepts`；单世界沙盘物理屏蔽正式联邦中继读写。
* **公开边界硬隔离**：`surface="public"` 物理禁止 `query_objects`、`work_items`、私有服务调用与柜台员工操作（`COUNTER_STAFF_FORBIDDEN`）；生产态 `OO_M0_LOCKED_ACTOR` 锁死会话重放与跨世界社会路由。

### 5.2 自动化六大架构边界门禁（[tests/test_architecture_boundaries.py](file:///Users/guci/work/openontology_v2/tests/test_architecture_boundaries.py)）

所有门禁均自带负向自测（Negative Self-Tests），CI/回归必跑：

| 门禁 | 守护目标 |
| :--- | :--- |
| **Gate 1 · PIM 纯洁性** | 自动扫描内核 DSL 与所有 M1 `domain/*.py`，100% 零 `sqlalchemy`/DB/HTTP/OS/Runtime 导入（AST + 干净子进程实证） |
| **Gate 2 · 分层依赖 DAG** | 严守单向依赖 `errors → dsl → runtime → serve / mcp`，零跨子包私有 `_xxx` 导入，严禁依赖 `examples/` 或 `qa/` |
| **Gate 3 · M1 行业词反向 AST 扫描** | 动态提取全部 M1 实体名，扫描 `openontology/` 与 `ui/src/*.js`，零行业词汇渗入 M2 底座 |
| **Gate 4 · 退役概念与 ERP 厂商禁令** | 严禁回流 `ontology_overlay`、`OverlayBuilder`、`__owned__`、`ingest_perception` 或具体 ERP 厂商名 |
| **Gate 5 · 核心单文件防膨胀上限** | 锁定核心文件行数上限（`dsl.py ≤ 4200`、`engine.py ≤ 2600`、`_m0_worker.py ≤ 3100`、`renderer.js ≤ 3300`），迫使功能按职责拆分子模块 |
| **Gate 6 · Git 卫生门禁** | 严禁跟踪 `.env`、密钥、数据库文件（`*.sqlite3`）或 `node_modules` |

---

## 6. 代码仓库地图与权威文档索引

### 6.1 核心目录结构

```text
openontology_v2/
├── openontology/                        # M2 平台底座（100% 领域无关）
│   ├── dsl.py / dsl_mermaid*.py         # 纯 PIM DSL、门禁与确定性 Mermaid 投影
│   ├── world.py / objectives.py / memory.py # 分形 WorldRef / @objective 意志律 / 内置双态记忆原语（RFC-0014）
│   ├── primitives.py / stereotypes.py / protocols.py # L0 原语、实体/理念原型与水平协议
│   ├── errors.py / serve.py / patterns/ # 受控异常、零依赖 HTTP/OpenAPI/A2A 网关与模式库
│   ├── runtime/                         # 身心一体化内核（engine / osdk / query / orm_compiler / security /
│   │                                    #   bindings / relay / society / counter_chat / inter_world_chat / directory /
│   │                                    #   gateway / adapters / sync_rules / clock / runner / openai_agents / brain_sim / falsifier /
│   │                                    #   work_barriers / multimodal / role_leases / memory_store / attachments / migrations）
│   ├── mcp/                             # 三套无头 MCP（builder_tools / fde_tools / m0_tools / _m0_worker* /
│   │                                    #   _workbench_dashboard / cards / workbench_harness / assets/m0_cards_app.html）
│   ├── federation/                      # 跨组织联邦总线、HTTP 传输、制度章程、实体对齐与梯度评估
│   └── distill/                         # 行业母体库自动化蒸馏编译器与四通道对抗探针
├── openontology_stdlib/                 # 标准本体母体库（l1/、l2/、natural_person_runtime、registry、宏观仿真）
├── plugins/
│   ├── antigravity-openontology/        # Antigravity 插件（唯一前端源码 ui/src/ + oo-* 技能与规则）
│   └── dsh-openontology-m0/             # DSH 右侧边栏插件（同源打包 lib/client.js + 物理隔离 Preset）
├── docs/                                # 权威架构文档、RFC 与双版手册
├── examples/                            # 参考业务本体示例（严禁被 M2 依赖）
└── tests/                               # 确定性 TDD、对抗回归、六大门禁与双端单测
```

### 6.2 延伸权威文档

| 类别 | 文档 |
| :--- | :--- |
| **使用与工程手册** | [业务用户手册](user_manual.md) · [Agent 工程手册](agent_engineering_manual.md) · [系统集成原理](principles/integration_principles.md) · [神经-符号正确性保证方法论](principles/correctness_assurance_methodology.md) · [M2 × oo-team 双会话协作规程](qa/m2_oo_team_dual_session_playbook.md) · [正交多场景验收矩阵](qa/m2_orthogonal_acceptance_matrix.md) |
| **M2 元模型与交互协议** | [RFC-0002 极简元模型](rfcs/rfc_0002_v4_clean_metamodel.md) · [RFC-0003 卡片协议](rfcs/rfc_0003_m0_card_protocol.md) · [RFC-0004 PIM 纯洁性与 PSM 透明](rfcs/rfc_0004_pim_purity_and_scale.md) · [RFC-0010 分形 WorldInstance](rfcs/rfc_0010_fractal_world_instance.md) · [RFC-0012 对外柜台与自然人私聊](rfcs/rfc_0012_public_role_counter_chat.md) · [RFC-0013 神经-符号组织完备性](rfcs/rfc_0013_neuro_symbolic_org_completeness.md) · [RFC-0014 企业双态记忆内核](rfcs/rfc_0014_enterprise_dual_memory.md) · [RFC-0011 统一契约（Draft）](rfcs/rfc_0011_unified_contract_fn.md) |
| **蒸馏、联邦与虚拟社会** | [RFC-0005 自动化蒸馏工厂](rfcs/rfc_0005_llm_ontology_distillation.md) · [RFC-0006 跨行业联邦与虚拟社会](rfcs/rfc_0006_federation_and_virtual_society.md) · [RFC-0007 虚拟社会 v2 制度章程](rfcs/rfc_0007_virtual_society_v2.md) · [RFC-0008 宏观经济实验室 v3](rfcs/rfc_0008_virtual_society_v3_macro_lab.md) |
