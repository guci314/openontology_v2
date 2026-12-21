# OpenOntology v4 架构设计规范（Architecture Constitution · 大道至简版）

> **核心定位**：极简、第一性原理驱动的企业/政务 **神经-符号双核世界模型（Neuro-Symbolic World Model）** 内核与 Python 面向对象 DSL。
> **核心哲学**：
> 1. **强耦合共享状态 vs 弱耦合类 Actor 协作（RFC-0002 v4）**：
>    - **强耦合内核**：`Entity`（状态、FSM、单实体 `@action`、全局 `@invariant`）承载自治域内唯一事实真源；
>    - **弱耦合主体（符号/联结对称）**：`Service`（确定性符号主体，实现/公开 `ServiceInterface`）与 `Role`（自主联结主体，实现/公开 `AgentInterface`），通过原生 `public = True` 或继承 `implements` 声明对外可见边界，**零 `Port`、零独立 `@query`、零网关路由杂质**；
>    - **正交异步机制**：`WorkItem(Entity)` 纯粹作为异步协作载体，与强耦合/弱耦合无关；
>    - **严格三层分离**：真源层（M2 PIM） / 治理核（Runtime + `RuntimeGateway` + 内部 `ontology_outbox`） / 投影层（OpenAPI 3.1 / A2A Card / MCP）；
> 2. **大脑 0 外部网络 IO**：`OntologyRuntime` 永远只执行纯本地计算与本地关系数据库事务，唯一写入口是通过 **`OSDK`** 调用受控 `Entity.@action` 或 `Service.@op`；
> 3. **事务发件箱 + Post-Commit 自动推送**：本地事务 `COMMIT` 产生 `WorkItem` 后，在事务外自动推送给收件人（内部 `Role` 自动唤醒 `RoleRunner`，外周接口自动派发给 `runtime.bind(...)` 绑定的适配器），彻底消灭轮询与数据库 Trigger（`Automation`）；
> 4. **屏蔽而不排斥**：Apache Camel、Spark、Flink、Debezium、ERP、飞书、WorkBuddy 全部收口在 `Adapter` 背后，绝不污染纯 PIM 内核。

---

## 1. 终极极简元模型与分层架构

### 1.1 M2 核心概念矩阵（最小完备集 · RFC-0002）

| 层次 \ 范式 | **符号主义（Symbolic · 确定性）** | **联结主义（Connectionist · 自主决策）** |
| :--- | :--- | :--- |
| **弱耦合契约（方向/信任无关）** | **`ServiceInterface`**<br>确定性服务契约 `@op(readonly=True\|False)` → **投影 OpenAPI 3.1** | **`AgentInterface`**<br>自主主体契约 `@skill(readonly=True\|False)` → **投影 A2A Agent Card**<br>通过 `onto.use(..., trust="organ"\|"counterparty")` 在协作边显式声明信任边界 |
| **内部主体（弱耦合实现者）** | **`Service`**<br>一等公民符号主体：跨实体原子编排 `@op` + 只读派生 `@op(readonly=True)`（`ReadContext`，零账本）；`public=True` 或继承 `ServiceInterface` 即对外公开 | **`Role`**<br>一等公民联结主体：`OSDK` 视野与权限（MRO 合并 `allowed_actions` / `can_delegate_to`）+ 自然语言 `@sop`；`public=True` 或继承 `AgentInterface` 即对外公开 |
| **强耦合共享状态（唯一真源）** | **`Entity`**<br>客观事物：结构化字段 + `Value` + `Ref[T]` + 状态机 + 单实体 `@action` + 全局 `@invariant` | **无（共享同一套 `Entity` 真源）**<br>联结主义不拥有第二套状态库；自然语言文档也是受治理的 `Entity` |

* **正交异步协作载体**：**`WorkItem(Entity)`**（纯粹的异步任务/交接单，既用于同本体内 `Role` 间异步派单，也用于跨边界异步派发；自带 `rls_scope` 保护异步人工结单）。
* **组合方式**：**`Ontology(extends=(...))`**（同事务域强耦合复用）与 **`public`/`implements` + `onto.use(...)`**（跨自治域/跨组织弱耦合分形对接）。
* **详细演进规范**：见 [RFC-0002](docs/rfc_m2_v4_clean_metamodel.md)（已替代 [RFC-0001](docs/rfc_m2_v3_evolution.md)）。

### 1.2 全景分层图（PIM vs Runtime）

```mermaid
flowchart TB
    subgraph PIM["模型层（PIM · openontology.dsl · 100% 零 SQLAlchemy / 零 IO）"]
        direction LR
        CNS["中枢本体｜Entity（@action / @invariant）+ Role（@sop）+ WorkItem"]
        PERI["外周契约｜ServiceInterface（OpenAPI）+ AgentInterface（organ / counterparty · A2A Card）"]
    end

    subgraph RUNTIME["运行时层（PSM · openontology.runtime）"]
        direction TB
        OSDK["OSDK（唯一受控编程边界）｜Actor 安全膜 · 类 LINQ ObjectSet · ObjectProxy · actions · 只读 Service"]
        ENGINE["OntologyRuntime（100% 纯本地大脑 · 零外部 IO）｜SQLAlchemy 2.0 Imperative Mapping · BEGIN / SAVEPOINT / ROLLBACK · @invariant · 追加式 Ledger"]
        BUS["Post-Commit 自动推送总线 & Clock｜事务外推送 WorkItem Inbox · 定时/法定时效 Clock"]
        subgraph BINDINGS["runtime.bind(Target, Impl) 依赖注入绑定"]
            direction LR
            RUNNER["RoleRunner｜自动唤醒内部 Role 跑 @sop（仅经 OSDK）"]
            SVC_AD["ServiceAdapter｜HelloWorld / ERP·CRM（Crosswalk + LastSyncedShadow + CAS） / RAG / Camel·Flink"]
            ORG_AD["OrganAdapter（trust=organ）｜WorkBuddy 编程器官 / 飞书·微信内部员工"]
            CP_AD["CounterpartyAdapter（trust=counterparty）｜零信任外部公司 / A2A + REA 信封"]
        end
        OSDK --> ENGINE
        ENGINE -->|"COMMIT 后释放事务"| BUS
        BUS --> RUNNER
        BUS --> SVC_AD
        BUS --> ORG_AD
        BUS --> CP_AD
        RUNNER -->|"仅经 OSDK 调 @action"| OSDK
        SVC_AD -->|"回报/感知经 OSDK 调 @action"| OSDK
        ORG_AD -->|"交产物经 OSDK 结单"| OSDK
        CP_AD -->|"回执经 OSDK 结单"| OSDK
    end

    subgraph EXT["外部物理世界与他人（全部对内部本体论无知）"]
        direction LR
        SYS["存量 CRM / ERP / HelloWorld / RAG"]
        ORGAN["编程 WorkBuddy / 内部人类员工"]
        OTHER["外部合作公司 / 竞标对手 / 公民"]
    end

    PIM -.->|"Imperative Mapping 编译装载"| ENGINE
    SYS <--> SVC_AD
    ORGAN <--> ORG_AD
    OTHER <--> CP_AD
```

---

## 2. 纯 PIM 模型层（`openontology.dsl`）

### 2.1 四象限声明范例

```python
from openontology import (
    Ontology, Entity, Role, ServiceInterface, AgentInterface, WorkItem, Value, Ref,
    TxContext, InvariantError, field, action, sop, skill,
)

onto = Ontology("demo")


# 1. 中枢 · 符号主义：Entity（纯 Python 面向对象 + 原生继承多态）
@onto.entity
class GreetingLog(Entity):
    log_id: str = field(primary_key=True)
    target_name: str
    status: str = "pending"          # pending -> greeted | failed
    greeting_text: str = ""
    remote_count: int = 0

    @action(roles=("GreeterRole", "HelloServiceBot"))
    def record_result(self, *, greeting: str, count: int) -> None:
        self.greeting_text = greeting
        self.remote_count = count
        self.status = "greeted"


# 2. 中枢 · 联结主义：Role（懂本体，经 OSDK 推演，不碰物理世界）
@onto.role
class GreeterRole(Role):
    """负责决定何时向客户发出问候，并审核结果。"""
    allowed_actions = ("request_greeting", GreetingLog.record_result, WorkItem.complete)

    @sop(trigger="收到需要向新客户致意的 WorkItem")
    def greet_customer(self) -> str:
        """检查客户信息，调用 request_greeting 派发问候任务给 HelloWorldService。"""


# 3. 外周 · 符号主义：ServiceInterface（确定性 OpenAPI 契约，零 HTTP 依赖）
class GreetResult(Value):
    greeting: str
    count: int


@onto.service_interface
class HelloWorldService(ServiceInterface):
    """外部确定性问候微服务契约（自动导出 OpenAPI 3.1）。"""
    def greet(self, name: str) -> GreetResult: ...


# 4. 外周 · 联结主义：AgentInterface（显式区分 organ vs counterparty，自动导出 A2A Card）
@onto.agent_interface
class WorkBuddy(AgentInterface):
    """自家外周编程器官（对本体论无知，受命执行 Command）。"""
    trust = "organ"
    protocol = "a2a/v1"

    @skill(input_modes=("text", "repo"), output_modes=("commit_sha", "test_report"))
    def implement_feature(self) -> str:
        """根据自然语言简报在代码仓完成实现与测试，交回 commit_sha 与测试报告。"""


@onto.agent_interface
class SupplierCorp(AgentInterface):
    """外部独立供应商公司（有独立商业意志，零信任边界，走 REA 信封）。"""
    trust = "counterparty"
    protocol = "open-ontology-rea-waist/v1"

    @skill(input_modes=("rea_offer",), output_modes=("rea_acceptance", "rea_rejection"))
    def quote_and_confirm(self) -> str:
        """接收标准采购要约，独立决定接受、拒绝或反要约。"""
```

### 2.2 为什么砍掉 `Automation`、`OverlayBuilder`、`ontology_overlay` 与 `ingest_perception`

| 被砍掉的旧机制 | 为什么彻底删除 | v2 极简替代 |
| :--- | :--- | :--- |
| **`ontology_overlay` + `__owned__`** | ETL 同步补丁污染纯本体表 | 外周 `SyncAdapter` 自管 `Crosswalk` + `LastSyncedShadow`（防回声）+ CAS（防并发冲突），经 `OSDK` 调局部 `@action` 双向同步 |
| **`OverlayBuilder`** | 本质是本体 `import` + 继承，不应造新概念 | `Ontology(extends=...)` + Python 原生继承/`override` + 全局 `@invariant` 兜底 |
| **`Automation`（类数据库 Trigger）** | 隐式因果链与幽灵循环是意大利面条头号元凶 | 同步因果显式写进 `@action`；异步协作显式发 `WorkItem` 由 Post-Commit 自动推送；时间驱动交由 `Clock` |
| **`ingest_perception` 后门 & 事务内 `settle`** | 破坏唯一写入口；在 DB 事务中做网络 IO 会锁库并撕裂一致性 | 所有外部写入一律经 `OSDK` 调受控 `@action`；外部调用一律在 DB `COMMIT` 后由发件箱异步/事务外执行 |

---

## 3. OSDK（中枢与适配器汇报的唯一受控边界）

通过 `sdk = runtime.osdk(actor)` 获取永久绑定 `Actor` 身份的强类型客户端：

* **类 LINQ 对象集合查询（零 SQL / 零表名 / 零显式 JOIN）**：
  ```python
  orders = (
      sdk.objects(CustomerProfile)
      .where(credit_limit__gte=5000)
      .traverse(SalesOrder)
      .where(status="confirmed", amount_total__gt=1000)
      .order_by("-amount_total")
      .limit(20)
      .all()
  )
  ```
  每一跳自动在 SQL `WHERE` 下推 RLS 隔离；`where` / `order_by` / `aggregate` 全部结构化拦截 `__masked_fields__` 防侧信道。
* **面向对象动作代理**：`order.confirm(note="ok")` 透明走 DB 事务、`@invariant` 与不可变账本；直接改属性 `order.status = "hack"` 物理抛出 `GovernanceViolationError`。
* **沙盘推演**：`sdk.actions.dry_run(...)` 复用 DB `SAVEPOINT` + `ROLLBACK TO SAVEPOINT`。
* **内部 `Service` 调用（只读派生 & 跨实体写编排）**：`sdk.services.invoke(ServiceCls, op, ...)`（`readonly=True` 跑在 `ReadContext` 只读代理视图，受 RLS 与脱敏封锁、零账本污染；写操作走完整 ACID 事务、`@invariant`、RBAC 与账本，支持 `sdk.services.dry_run(...)`）。
* **纯只读外部契约查询（零副作用）**：通过 `sdk.call_readonly(Target, op_or_skill, ...)`（兼容 `call_readonly_service`）直接查询只读外部 `ServiceInterface` 或只读 `AgentInterface`，不建 `WorkItem`。
* **托管同步短发件箱（事务外）**：`Role` 在事务外可通过 `sdk.invoke_external(Target, op, idempotency_key=..., dry_run=...)` 发起托管同步外部调用（持久化在 Runtime 内部表 `ontology_outbox` 与账本中，**零污染领域 `work_items` 表**，支持幂等重放、超时 `AMBIGUOUS` 对账与 `dry_run`；严禁在写事务内调用）。
* **受控入站网关（`RuntimeGateway` · Layer B）**：`RuntimeGateway(runtime, resolve_actor=..., sync_agent_timeout_seconds=...)` 仅允许暴露本体中 `public=True` 的 `Service` 与 `Role`，强制映射非 `admin`/非 `unmasked` 受控 `Actor` 与 `rls_tags`，并承接同步联结调用的 `202 PENDING` 降级。

---

## 4. 运行时层（`OntologyRuntime` · PSM）

1. **纯本地大脑引擎**：SQLAlchemy 2.0 Imperative Mapping 编译纯 PIM `Entity` 为真实关系表与 Joined-Table 多态；仅附加 `ontology_registry`、`ontology_actors`、`ontology_outbox`、`ontology_webhook_receipts` 与不可变追加式 `ontology_ledger`（附 DB 防 `DELETE` 与防 `UPDATE` 双触发器）。
2. **Post-Commit 自动推送总线（Inbox Auto-Dispatch）**：本地 DB 事务 `COMMIT` 落盘新 `WorkItem` 后，在事务外自动路由推送给 `runtime.bind(Target, Impl)` 绑定的处理器（`RoleRunner` / `ServiceAdapter` / `OrganAdapter` / `CounterpartyAdapter`），彻底消除轮询。
3. **一等时间源 `Clock`**：支撑行政法定时效、账期逾期、周期任务；到期自动经 `OSDK` 调用受控 `@action` 或投递 `WorkItem`。
4. **屏蔽而不排斥重型中间件**：Apache Camel、Kafka、Debezium、Flink、Spark 均可无缝藏在 `Adapter` 背后，进大脑走 `OSDK`，出大脑走 `WorkItem`。
5. **无头优先（Headless-First）两层架构（彻底解耦 GUI）**：
   * **Layer 1 · 无头确定性 MCP 层（`openontology.mcp`）**：零草稿态 AST 同步包袱，以纯 Python 源码为唯一事实源，暴露三组极薄的无头确定性 MCP 服务（`python -m openontology.mcp [builder|fde|m0]`）：
     * **Builder MCP（6 工具）**：`list_ontologies` / `inspect_ontology` / `check_pim_gates` / `simulate_scenario` / `run_brain_simulation` / `run_domain_tests`；
     * **AI-FDE MCP（5 工具）**：`list_unbound_targets` / `verify_wiring` / `verify_sync_adapter` / `verify_push_flow` / `inspect_ledger`；
     * **M0 / OSDK MCP（10 工具）**：`open_session` / `get_role_handbook` / `query_objects` / `invoke_action` / `dry_run_action` / `work_items` / `call_readonly_service` / `world_ops` / `open_m0_workbench` / `list_active_sessions`——采用会话级隔离常驻 Worker 子进程，默认硬禁 `admin`、`unmasked=True` 与非管理员通配符 `rls_tags="*"`（支持 `OO_M0_LOCKED_ACTOR` 全属性硬锁；`world_ops` 中的 `ActorDirectory` 写操作 `register_actor` / `update_actor` / `disable_actor` / `enable_actor` 严格限 `admin`/`system` 权限），持久化大脑状态落在 `<ontology>/data/brain.sqlite3`（WAL + Schema Drift 检测 + 时钟水位），外周 `Crosswalk` / `LastSyncedShadow` 物理隔离在 `<ontology>/data/adapters.sqlite3`（零污染大脑库）。
   * **Layer 2 · 自然语言交互与原生 MCP Apps 卡片层（`plugins/antigravity-openontology/skills/`）**：开发态通过 `oo-team`（`leader` + `builder` + `ai-fde`）驱动 Builder/FDE MCP 完成建模与接线；运行态通过独立的 `/oo-run` 驱动 M0 MCP 与原生四卡片（`Role` / `Entity` / `Service` / `Mailbox`），以受控 `Role` 或 `AgentInterface(organ)` 身份按 `@sop` 操作持久化 M0 世界。
   * **未来 Layer 3 · 可选 GUI**：纯只读/表单投影层，直接消费 Layer 1 MCP 返回的确定性 JSON，绝不反向污染核心逻辑。
   * **三类 Agent 清晰分工**：**Builder Agent** 写纯 PIM 源码并用 Builder MCP 验真；**AI-FDE** 写企业 Runtime 装配脚本并用 FDE MCP 证伪；**业务 Agent（`Role` / `/oo-run`）** 仅通过 `OSDK`（`oo-m0` MCP）在 M0 世界中运行，严禁读写源码或绕过 `@action`。

---

## 5. 不可妥协的工程红线（Architectural Gates）

1. **Gate 1（PIM 绝对纯洁性）**：`openontology/dsl.py`、`openontology/__init__.py` 及全部 M1 领域模块（自动扫描 `examples/*/domain/*.py`）100% 零 `sqlalchemy`、零 DB 驱动、零 HTTP/IO 导入，且零网关路由/鉴权/传输协议配置污染（AST + 独立子进程实证）。
2. **Gate 2（M2 通用性、单向依赖与零 ETL/overlay 污染）**：内核严禁夹带行业实体、ERP 供应商标识或任何 `overlay` 表结构，严守单向包分层（`errors -> dsl -> runtime -> serve / mcp`，零跨层私有导入与反向依赖），并通过完全虚构领域盲测与静态 AST 边界门禁（`tests/test_architecture_boundaries.py`）。
3. **Gate 3（唯一写治理入口 & 零事务内网络 IO）**：一切状态变更必须经 `Entity.@action` 或 `Service.@op(readonly=False)` + 本地 DB 事务 + `@invariant` + 不可变账本（防 `DELETE`/`UPDATE`）；默认 Fail-Closed RBAC（未授权岗位与无目标 `WorkItem` 默认拒绝）；`Service.@op(readonly=True)` 零写副作用零账本；严禁在写事务内发起外部网络调用。
4. **Gate 4（信任与意志隔离）**：外部 `ServiceInterface` 与 `AgentInterface` 对内部本体完全无知且拿不到裸 `OSDK`；`onto.use(AgentInterface, trust=...)` 强制在协作边显式区分 `organ` 与 `counterparty`，并在 `runtime.bind()` 强校验适配器 `trust` 对齐。
5. **Gate 5（安全膜与防侧信道）**：`__masked_fields__ ⊥ __indexed_fields__`，脱敏列在查询谓词、排序、聚合、`Service.@op(readonly=True)`、`WorkItem.rls_scope` 与 `read_sql`（含别名/函数/系统表拦截与 RLS 下推）中全面结构化封锁；严禁非管理员持有 `rls_tags="*"` 或凭未受信任 HTTP 头伪造 RLS。
6. **Gate 6（公开边界与封装完整性）**：`public Service` 的 `@op` 入参/返回值仅允许基础类型、集合与不可变 `Value`（递归穿透嵌套 `Value` 字段），编译期禁止暴露内部 `Entity` 或 `Ref[T]`；显式继承 `ServiceInterface`/`AgentInterface` 的 `Service`/`Role` 编译期强校验契约签名完备；`RuntimeGateway` 仅允许暴露 `public=True` 的 `Service`/`Role`，严禁解析出 `role="admin"`、`unmasked=True` 或通配符 `rls_tags="*"`。
