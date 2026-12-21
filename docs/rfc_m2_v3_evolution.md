# RFC-0001: OpenOntology M2 元模型分形化与正交治理演进（v2 → v3）

- **状态**: Superseded by [RFC-0002](rfc_m2_v4_clean_metamodel.md)（已由 RFC-0002 收敛取代：移除 `ProvidedPort`/`RequiredPort`/独立 `@query`/`WorkItem.dispatch_mode`，引入 `Service` 一等公民与 `public`/`implements` 可见性语义）
- **基准版本**: OpenOntology v2（[architecture.md](../architecture.md)、[openontology/dsl.py](../openontology/dsl.py)）
- **影响范围**: `openontology/dsl.py`, `openontology/__init__.py`, `openontology/runtime/{engine,osdk,query,adapters,runner}.py`, `openontology/mcp/{builder_tools,fde_tools,m0_tools}.py`
- **兼容性策略**: 增量演进 + 兼容别名过渡（现有 v2 领域模型可平滑运行与分步迁移）

---

## 1. 摘要（Executive Summary）

OpenOntology v2 确立了极简、纯 PIM（零 ORM / 零 IO）的 `2 × 2` 神经-符号元模型与 `WorkItem` Post-Commit 推送总线。但在跨组织协作、只读领域推导、同步有副作用外部调用以及多协议集成等场景下，当前 M2 暴露出四个结构性不对称。

本 RFC 提出在不破坏 `2 × 2` 最小完备性与五道核心工程门禁的前提下，对 M2 做四项正交演进：

1. **契约与端口解耦，实现分形同构（`Provided ⇄ Required`）**：将 `ServiceInterface` 与 `AgentInterface` 升级为方向无关、信任无关的纯协议契约；同一契约既可被本体 `provide(...)` 对外暴露，也可被另一自治本体 `require(...)` 接入，并将 `trust` 从契约类属性下沉为连接端口的关系属性。
2. **拆清“副作用”与“交互时序”两根正交轴**：在 `@op` / `@skill` 级别显式声明 `mode="sync" | "async"` 与 `readonly=True | False`，同时为符号与联结接口提供完备的 4 象限交互语义，并以 Runtime 托管短发件箱减轻同步有副作用出站胶水，同时绝不放松 Gate 3（事务内 0 外部 IO）。
3. **补齐中枢纯只读推导原语 `@query`**：以 `ReadContext` 承载跨实体只读计算/推导，不开启写事务、不污染 `ontology_ledger`，自动继承 RLS 下推与防侧信道保护。
4. **严守“唯一真源（M2 PIM） / 治理核（Runtime） / 投影层（Wire Protocols）”三层分离**：OpenAPI 3.1、A2A Agent Card、MCP Tools 以及未来可选的 GraphQL / OData 均作为 M2 真源的确定性投影输出，绝不反向污染元模型。

---

## 2. 动机与现状诊断（Motivation & Gap Analysis）

对照当前仓库实现，现有 v2 M2 存在 5 处具体缺口：

### Gap 1：外周契约单向不对称，无法构成自治本体间的分形同构
- **现状证据**：`Ontology.service_interfaces` 与 `Ontology.agent_interfaces`（[openontology/dsl.py](../openontology/dsl.py#L1017-L1018)）目前 **100% 仅表示出站依赖（Required）**，运行时由 `runtime.bind(Target, Adapter)` 注入实现（[openontology/runtime/engine.py](../openontology/runtime/engine.py#L369-L402)）。`export_openapi()` 与 `export_agent_cards()`（[openontology/dsl.py](../openontology/dsl.py#L1145-L1149)）导出的是“本大脑要求外部长什么样”，而非“本本体向外界暴露什么能力”。
- **问题**：当买方本体 A 通过 `SupplierCorp(AgentInterface)` 对接卖方本体 B 时，若 B 同样用 OpenOntology 构建，B 无法在 M1 中声明“对外提供 `SupplierCorp` 契约并隐藏自身内部 `Entity` 与 `Role`”。当前 B 只能暴露内部 `OSDK` / `export_mcp_tools`，直接暴露给外部公司会击穿零信任隔离（Gate 4）。

### Gap 2：`trust` 归属错位（写死在节点而非关系边）
- **现状证据**：`AgentInterface` 强制将 `trust = "organ" | "counterparty"` 声明为类属性（[openontology/dsl.py](../openontology/dsl.py#L897-L906)）。
- **问题**：在分形网络中，信任等级是**连接关系（Edge）**的属性，而非**主体（Node）**的固有属性。同一个子公司本体提供的制造服务契约，对集团母公司而言是 `trust="organ"`，对外部采购客户而言则是 `trust="counterparty"`。将 `trust` 绑定在契约类上会导致同一契约无法复用。

### Gap 3：交互时序（`sync`/`async`）与副作用（`readonly`/`mutating`）耦合
- **现状证据**：
  1. `@readonly` 目前只存在于 `ServiceInterface`（[openontology/dsl.py](../openontology/dsl.py#L602-L609)），`AgentInterface` 的 `@skill` 没有只读语义，导致纯只读同步联结咨询（例如无状态外部审核/问答 Agent）要么降格伪装成 `ServiceInterface`，要么被迫走 `WorkItem` 写账本。
  2. M2 未建模 `sync` vs `async`：50ms 同步返回的 `HelloWorldService.greet` 与数小时回调的外部批处理在 OpenAPI 导出中全部写死为 `200 OK`（[openontology/dsl.py](../openontology/dsl.py#L795)）；同步即返的 `OrganAdapter(executor=...)` 与挂起等待飞书点击的 `OrganAdapter(executor=None)` 在 M2 层完全不可区分（[openontology/runtime/adapters.py](../openontology/runtime/adapters.py#L531)）。
  3. 调用一个同步有副作用外部接口（如 `HelloWorldService.greet`）必须手写两段 `@action` + 显式 `WorkItem` + `on_completed` 回调（见 [tests/test_thought_experiments.py](../tests/test_thought_experiments.py#L66-L154)），样板过重。

### Gap 4：中枢内部缺少跨实体纯只读推导原语
- **现状证据**：中枢当前只有单对象 `@property` 与写事务 `@action`。
- **问题**：跨实体只读口径（如“客户可用授信余额 = 额度 - 未结清订单总额”、“账龄汇总”）无法写成 `@property`；写成 `@action` 会白白开启写事务并污染 `ontology_ledger`；散落在 `Role` 的 SOP 或调用方 `OSDK` 链式查询中则导致领域知识流失、无法复用，也无法被对外暴露接口直接绑定。

### Gap 5：三处已识别的细粒度实现缺陷
1. **`WorkItem` 弱类型构造**：`WorkItem(to_target="...", operation="...", payload={...})` 依赖裸字符串与无校验字典，拼写错误或入参漂移只能拖到运行时派发阶段才暴露。
2. **异步人工结单丢 RLS 标签**：`OrganAdapter.handle_work_item` 同步路径提取了 `_work_item_rls_tags`（[openontology/runtime/adapters.py](../openontology/runtime/adapters.py#L536-L537)），但异步人工结单 `submit_async_result`（[openontology/runtime/adapters.py](../openontology/runtime/adapters.py#L567)）构造 `Actor` 时未传递 `rls_tags`，若 `WorkItem` 子类包含 `rls_tag=True` 字段会被 RLS 拦截报错。
3. **`Role` 继承覆盖问题**：`Role.compile_spec()` 沿 `__mro__` 收集 `@sop`，但 `allowed_actions` 与 `can_delegate_to` 仅读取子类自身属性（[openontology/dsl.py](../openontology/dsl.py#L726-L739)），子类重定义时意外抹除父类权限与委派列表。

---

## 3. 设计原则与非目标（Design Principles & Non-Goals）

### 3.1 严格三层分离
```text
Layer A: 真源层（M2 元模型 · 纯 PIM）
  职责：以最小完备原语定义世界结构、状态约束、岗位意图与分形边界（零 ORM / 零协议框架 / 零 IO）
            │
            ▼ 编译装载
Layer B: 治理核（OntologyRuntime · PSM）
  职责：本地 ACID 事务、FSM、全局 @invariant、不可变 Ledger、SAVEPOINT dry_run、
        每跳 RLS 下推、反侧信道拦截、Post-Commit Outbox 与外部适配器隔离
            │
            ▼ 确定性投影
Layer C: 投影层（Wire / Protocol Projections）
  职责：OpenAPI 3.1、A2A Agent Card、MCP Tools、Mermaid，以及可选 GraphQL / OData 查询接口
```

### 3.2 明确的 Non-Goals（本 RFC 刻意不做的事）
1. **不新增内部 `DomainService` / `ApplicationService` 类**：
   - 事务/权限/账本已由 `OntologyRuntime` 接管；跨实体写由顶层 `@action` 承载；非确定性流程编排由 `Role(@sop)` 承载；对外防腐门面由 `Provided ServiceInterface` 承载。引入传统内部 Service 层只会把充血 `Entity` 退化为贫血数据表。
2. **不以 OData / GraphQL 替换纯 Python M2 作为底层框架**：
   - OData / GraphQL 缺乏联结主义原语（`Role` / `@sop` / `AgentInterface` / `trust`）、缺乏事务发件箱与防侧信道执行治理，且 OData 默认偏向表级 `PATCH` CRUD（与唯一受控 `@action` 原则相悖）。它们只应处于 Layer C 投影层。
3. **不放松 Gate 3（大脑事务内 0 外部网络 IO）**：
   - 即使引入同步有副作用外部调用语法糖，也绝不允许在业务 `@action` 的 DB 事务内发起外部网络调用；任何外部副作用必须先经本地短事务落盘意图与幂等键。
4. **不将 `ServiceInterface` / `AgentInterface` 强限定为同步、把异步彻底剥离给无契约的 `WorkItem`**：
   - `Interface` 是静态契约，必须同时覆盖同步与异步；`WorkItem` 是异步长任务的动态运行载体，二者正交。

---

## 4. 目标 M2 元模型规范（Proposed M2 Metamodel）

### 4.1 最小完备原语集与四根正交轴

v3 M2 维持 **6 个顶层概念**（内核 2 元 + 纯协议契约 2 元 + 1 异步载体 + 1 组合容器），由 4 根正交轴完整刻画边界：

| 正交轴 | 取值 | 作用范围 |
| :--- | :--- | :--- |
| **计算范式** | `Symbolic` \| `Connectionist` | `Entity`/`ServiceInterface` vs `Role`/`AgentInterface` |
| **端口方向** | `Required`（出站） \| `Provided`（入站） | `Ontology.require(...)` vs `Ontology.provide(...)` |
| **副作用** | `readonly=True` \| `readonly=False` | 决定是否允许免 Outbox 直调、是否记入 `ontology_ledger` |
| **交互时序** | `mode="sync"` \| `mode="async"` | 决定请求-响应即返（`200`）还是长任务挂起/显式 `WorkItem`（`202`） |

```mermaid
classDiagram
    direction TB

    class Ontology {
        +str name
        +list~Ontology~ parents
        +extend(parent)
        +entity(cls)
        +role(cls)
        +action(fn)
        +query(fn)
        +invariant(fn)
        +require(contract, trust)
        +provide(contract, bindings_or_entry_role)
        +export_provided_openapi() dict
        +export_required_openapi() dict
        +export_provided_agent_cards() dict
        +export_required_agent_cards() dict
        +export_mcp_tools(role) list
    }

    class Entity {
        <<CNS Symbolic>>
        +field(pk/index/masked/rls_tag)
        +Value / Ref~T~
        +__transitions__
    }

    class ActionSpec {
        <<@action Mutating>>
        +str name
        +type entity_cls
        +tuple roles
        +BaseModel params_model
    }

    class QuerySpec {
        <<@query Readonly>>
        +str name
        +tuple roles
        +BaseModel params_model
        +type return_type
    }

    class InvariantSpec {
        <<@invariant>>
        +str name
        +str code
    }

    class Role {
        <<CNS Connectionist>>
        +tuple allowed_actions
        +tuple allowed_queries
        +tuple can_delegate_to
        +@sop
    }

    class WorkItem {
        <<M2 Built-in Async Outbox>>
        +str item_id
        +str from_role
        +str to_target
        +str operation
        +dict payload
        +str status
        +dict rls_scope
        +for_port(port_op, payload) WorkItem
    }

    class ServiceInterface {
        <<Direction-Agnostic Symbolic Contract>>
        +@op(mode, readonly)
    }

    class AgentInterface {
        <<Direction-Agnostic Connectionist Contract>>
        +str protocol
        +@skill(mode, readonly, modes)
    }

    class RequiredPort {
        <<Outbound Attachment>>
        +str name
        +type contract
        +Literal trust
    }

    class ProvidedPort {
        <<Inbound Facade Attachment>>
        +str name
        +type contract
        +dict bindings
        +str entry_role
        +str actor_role
    }

    Ontology o-- "0..*" Ontology : extends (同域共享ACID)
    Ontology *-- "1..*" Entity
    Ontology *-- "0..*" ActionSpec
    Ontology *-- "0..*" QuerySpec
    Ontology *-- "0..*" InvariantSpec
    Ontology *-- "0..*" Role
    Ontology *-- "0..*" RequiredPort : require()
    Ontology *-- "0..*" ProvidedPort : provide()

    Entity <|-- WorkItem
    RequiredPort --> ServiceInterface
    RequiredPort --> AgentInterface
    ProvidedPort --> ServiceInterface
    ProvidedPort --> AgentInterface
    ProvidedPort ..> ActionSpec : binds mutating op
    ProvidedPort ..> QuerySpec : binds readonly op
    ProvidedPort ..> Role : dispatches inbound agent
    WorkItem ..> RequiredPort : typed async dispatch
    WorkItem ..> Role : inbox wake-up
```

### 4.2 中枢内核增补：`@query`、`ReadContext` 与 `Role` 继承修正

#### 1. `ReadContext` 协议与 `@onto.query`
- 新增纯读协议 `ReadContext`（`TxContext` 的只读超集/父协议）：
  - 提供 `actor`, `ontology`, `get(cls, pk)`, `require(cls, pk)`, `follow(entity, ref_field)`, `query(cls, **filters)`；
  - **不包含** `add` / `save` / `delete`；
  - 运行时强制运行在只读会话快照中，若代码通过绕过方式试图修改托管对象并 flush，直接抛 `GovernanceViolationError("READONLY_QUERY_MUTATION")`。
- `@onto.query(roles=..., description=...)`：
  - 由函数签名自动编译 Pydantic `params_model` 与 `return_type`（支持 `Value`、基础类型、列表等）；
  - 每次查询自动执行 RLS 隔离与 `__masked_fields__` 脱敏/防侧信道拦截；
  - **不开启写事务、不写入 `ontology_ledger`**；
  - 可被中枢 `Role`（经 `OSDK` / MCP）调用，也可被 `Provided ServiceInterface` 直接绑定。

#### 2. `Role` 继承语义修正
- 新增 `allowed_queries: ClassVar[tuple[Any, ...]] = ()`。
- `Role.compile_spec()` 沿 `cls.__mro__`（从基类到子类逆序合并并去重）聚合 `allowed_actions`、`allowed_queries`、`can_delegate_to` 与 `@sop`；如需显式收缩父类权限，提供类属性 `__inherit_permissions__: ClassVar[bool] = True` 显式开关。

### 4.3 方向无关的纯协议契约：`ServiceInterface` 与 `AgentInterface`

契约类**不再需要绑定特定 `Ontology` 即可独立定义**，也不携带 `trust`：

```python
# ServiceInterface: 使用 @op 显式声明交互时序与副作用
class InventoryApi(ServiceInterface):
    """库存确定性服务契约（导出 OpenAPI 3.1）。"""

    @op(mode="sync", readonly=True)
    def check_stock(self, sku: str) -> StockCheck: ...

    @op(mode="sync", readonly=False)
    def reserve_stock(self, sku: str, qty: int) -> str: ...

    @op(mode="async", readonly=False)
    def reconcile_batch(self, batch_id: str) -> BatchReport: ...


# AgentInterface: 使用 @skill 显式声明 mode 与 readonly；不包含 trust！
class SupplyAgent(AgentInterface):
    """供应链自主协商契约（导出 A2A Agent Card）。"""
    protocol = "open-ontology-rea-waist/v1"

    @skill(mode="sync", readonly=True, input_modes=("text",), output_modes=("text",))
    def consult_lead_time(self) -> str:
        """纯只读同步咨询标准交期与合规要求，不构成商业承诺。"""

    @skill(mode="async", readonly=False, input_modes=("rea_offer",), output_modes=("rea_acceptance", "rea_rejection"))
    def negotiate_quote(self) -> str:
        """异步多轮协商采购报价与履约条款。"""
```

默认规则：
- `ServiceInterface` 中未标 `@op` 的方法默认 `mode="async", readonly=False`（兼容 v2 安全默认值，防止未标注副作用接口误走同步直调）；
- 旧装饰器 `@readonly` 保留为 `@op(mode="sync", readonly=True)` / `@skill(mode="sync", readonly=True)` 的等价简写。

### 4.4 双向分形端口：`onto.require(...)` 与 `onto.provide(...)`

#### 1. 出站挂载：`onto.require(...)`
```python
buyer.require(InventoryApi)                                     # trust 默认 "system"
buyer.require(SupplyAgent, trust="counterparty", alias="MainSupplier")
buyer.require(FeishuApproval, trust="organ")
```
- **强约束**：挂载 `AgentInterface` 时，**必须显式传入 `trust="organ"` 或 `trust="counterparty"`**，否则编译期抛出 `ValueError`（将 Gate 4 精准落实在连接边上）。
- 支持 `alias`：允许同一本体接入多个遵循同一契约的不同外部实例（如 `SupplierA`、`SupplierB` 共用 `SupplyAgent` 契约）。

#### 2. 入站挂载：`onto.provide(...)`
```python
# 1) 对外暴露符号契约（OpenAPI 3.1 / 可选 GraphQL）
supplier.provide(
    InventoryApi,
    bindings={
        "check_stock": query_stock,            # readonly=True -> 必须绑定 @query
        "reserve_stock": SkuInventory.reserve, # sync + mutating -> 必须绑定 @action
        "reconcile_batch": "WarehouseRole",    # async -> 绑定目标内部 Role 或入口 @action
    },
    actor_role="ExternalApiGateway",
    rls_from_context=("tenant_id",),           # 声明入站鉴权上下文映射到内部 RLS 标签
)

# 2) 对外暴露联结契约（A2A Agent Card）
supplier.provide(
    SupplyAgent,
    entry_role=SalesDesk,                      # 内部承接前台 Role
    readonly_role=SalesAdvisor,                # 可选：用于 sync+readonly 技能的只读 Role
    actor_role="ExternalA2AGateway",
    rls_from_context=("counterparty_id",),
)
```
- **编译期强校验**：
  - `readonly=True` 的操作只能绑定 `@query`（不允许绑定写 `@action`）；
  - `sync + readonly=False` 的符号操作必须绑定已注册的 `@action`，且该 `actor_role` 在权限矩阵中合法；
  - `bindings` 必须覆盖契约声明的全部操作，缺漏即在建模期报错。

### 4.5 强类型与 RLS 自持的 `WorkItem`

1. **新增 `rls_scope: dict[str, str] = field(default_factory=dict)`**：
   - `WorkItem` 创建时记录发起方相关的 RLS 作用域标签；
   - 外周适配器（包括异步人类审批 `OrganAdapter.submit_async_result`）结单时直接从持久化的 `rls_scope` 恢复最小权限 `Actor.rls_tags`，彻底修复异步结单丢 RLS 缺陷。
2. **新增强类型工厂 `WorkItem.for_port(...)`**：
   ```python
   tx.add(
       WorkItem.for_port(
           buyer.required("MainSupplier"),
           operation="negotiate_quote",
           item_id="WI-Q-1",
           from_role=tx.actor.role,
           summary="Request quote for 500 units of SKU-A",
           payload={"sku": "SKU-A", "qty": 500},  # 构造期即按契约 Schema 校验
       )
   )
   ```
   - 构造期校验目标端口存在、操作名合法且为异步（或显式发件箱）契约、入参符合 Pydantic Schema；仍向后兼容直接构造 `WorkItem(...)` 或其 M1 子类。

---

## 5. 运行语义矩阵与治理红线（Execution Semantics）

### 5.1 全量交互语义真值表

| `(mode, readonly)` | **Provided（对外暴露 / 入站）** | **Required（接入外部 / 出站）** |
| :--- | :--- | :--- |
| **`sync` + `readonly=True`** | 直接在只读快照执行绑定的 **`@query`**（符号）或只读 `Role` 咨询（联结）；不写账本；返回 `200 OK`。 | 允许在事务外经 `sdk.call(port_op, ...)` **免 `WorkItem` 同步直调**（`ServiceInterface` 与 `AgentInterface` 对称支持）。 |
| **`sync` + `readonly=False`** | **符号**：开启单笔本地事务执行绑定 `@action` → FSM → `@invariant` → 写账本 → `COMMIT` → 同步返回 `200 OK`。<br>**联结**：以超时预算唤醒 `entry_role` 经 OSDK 跑受控 `@action` 同步返回；若中途触发异步人工/外周等待，执行 **Sync-to-Async 降级**返回 `202 / PENDING + task_id`。 | **绝对禁止在 `@action` 事务内直调！**<br>在事务外（如 `Role` 推理中）提供 `sdk.invoke_external(port_op, ...)`，由 Runtime 执行**托管隐式短发件箱**（见 5.2），对外呈现同步返回值，内部 100% 守住账本、幂等键与 `dry_run`。 |
| **`async` + 任意 `readonly`** | 入站网关以受控入口 `@action` 原子落盘一条 `OPEN` 态 **`WorkItem`**（记入账本），立即返回 `202 Accepted + item_id`，Post-Commit 唤醒目标内部 `Role` 异步处理并回执。 | 在 `@action` 事务内通过 `WorkItem.for_port(...)` 显式落盘，事务 `COMMIT` 后由 Post-Commit 总线异步派发至绑定 Adapter，长生命周期跟踪并经 OSDK 结单。 |

### 5.2 Runtime 托管短发件箱规范（解决同步有副作用出站胶水）

当 `Role`（在 DB 事务外）调用 `sdk.invoke_external(port_op, **kwargs)` 且目标操作声明为 `mode="sync", readonly=False` 时，Runtime 按以下严格三阶段执行：

```mermaid
sequenceDiagram
    participant Role as 中枢 Role (事务外)
    participant RT as OntologyRuntime
    participant DB as Brain DB & Ledger
    participant Ext as 外部 OpenAPI / A2A

    Role->>RT: sdk.invoke_external(port_op, params, dry_run?)
    RT->>DB: 短事务 1: 校验 RBAC + 写入 OUTBOX_PENDING(idempotency_key) + 记账
    alt dry_run == True
        RT->>DB: SAVEPOINT ROLLBACK
        RT-->>Role: 返回 DRY_RUN 预览（零外部网络 IO）
    else dry_run == False
        RT->>DB: COMMIT（释放 DB 锁）
        RT->>Ext: 事务外同步 HTTP / A2A 调用（携带 idempotency_key）
        Ext-->>RT: 返回结果 / 超时异常
        RT->>DB: 短事务 2: 落盘 OUTBOX_SUCCEEDED / FAILED / AMBIGUOUS + 记账
        RT-->>Role: 同步返回类型化结果或结构化错误（含 idempotency_key 供对账）
    end
```

**明确适用边界（禁止误用）**：
- **适用**：`Role` 独立发起的单步外部同步操作（如发问候、发通知、查/建外部轻量记录、调即时工具 Agent），不要求与本地业务实体修改处于同一笔原子 DB 事务。
- **不适用**：若业务要求“**修改本地实体状态（如订单置为 `paying`）与发出外部副作用指令（如扣款）必须原子同生共死**”，则**严禁**拆成 `invoke_action` + `invoke_external`，**必须**继续在单个 `@action` 事务内显式 `tx.add(WorkItem.for_port(...))`。

### 5.3 同域扩展 vs 分形对接的建模边界

| 维度 | `Ontology(extends=...)` | `Provided ⇄ Required` 分形端口 |
| :--- | :--- | :--- |
| **事务边界** | 共享同一大脑数据库与单笔 ACID 事务 | 各自独立数据库、独立账本、最终一致性 |
| **全局不变量** | 共享同一套同步 `@invariant` 兜底 | 各自守护自身 `@invariant`，彼此对内部实体完全无知 |
| **典型场景** | 企业内核心域扩展（如 `retail_o2c` 扩展 `std_o2c`） | 跨企业（买方 ↔ 供应商）、强隔离部门/子公司、异构系统边界 |

---

## 6. 投影层规范（Deterministic Projections）

所有外部协议均由 M2 真源确定性编译，不维护第二份手写 Schema：

1. **OpenAPI 3.1 双视图导出**：
   - `onto.export_provided_openapi()`：供外部客户端/API 网关消费。`mode="sync"` 生成 `200` 响应（`readonly=True` 优先 `GET` / `x-readonly: true`，`readonly=False` 为 `POST`）；`mode="async"` 生成 `202 Accepted`（返回 `item_id` 与状态查询路径）。
   - `onto.export_required_openapi()`：供 AI-FDE 接线校验与 Mock 测试生成使用。
2. **A2A Agent Card 双视图导出**：
   - `onto.export_provided_agent_cards()`：暴露本本体作为独立 Agent 的能力卡片，显式标注 `ontologyAware: false`、每个 skill 的 `interactionMode: "sync" | "async"` 与 `readonly: bool`（**不包含 `trust`**，由调用方自行决定信任边界）。
   - `onto.export_required_agent_cards()`：附带 `edgeTrust: "organ" | "counterparty"` 供内部审计与接线检查。
3. **可选符号图查询投影（GraphQL / OData 子集，独立扩展包 `openontology.projections`）**：
   - **GraphQL（推荐优先，如基于 Strawberry）**：
     - `Entity` + `Ref[T]` + `@query` → 编译为只读 `Query`（底层直连 [query.py](../openontology/runtime/query.py)，每跳强制 RLS 下推与防侧信道拦截）；
     - 仅限 `Provided ServiceInterface` 显式暴露的 `@action` → 编译为 `Mutation`（严禁生成裸表 CRUD `updateXxx`）；
     - `WorkItem` 状态变更 → 可选投影为 `Subscription`。
   - **OData v4**：仅按需对接企业 BI/SAP 场景时，将 `Entity`/`@query`/`Provided @action` 分别映射为 EDM `EntityType`/`Function`/`Action`，关闭通用 `PATCH/DELETE`。
4. **MCP 层演进**：
   - **Builder MCP**：`inspect_ontology` 返回分离的 `provided_ports`、`required_ports`、`queries` 与更新后的 2×2+端口 Mermaid 图；
   - **AI-FDE MCP**：`list_unbound_targets` / `verify_wiring` 仅要求为 `required_ports` 与内部 `roles` 绑定外部适配器/LLM，同时静态验证 `provided_ports` 的全部入站绑定完整且不越权；
   - **M0 MCP**：新增 `invoke_query` 工具（调用 `@query` 不污染账本），将 `call_readonly_service` 泛化为 `call_readonly_port`（同时支持只读 `ServiceInterface` 与只读 `AgentInterface`），并在受控策略下支持 `invoke_external_sync`。

---

## 7. 不可妥协的工程门禁演进（Architectural Gates v3）

在现有 Gate 1–5 基础上（见 [architecture.md](../architecture.md#L199-L205)），演进校验内容并新增 **Gate 6**：

1. **Gate 1（PIM 绝对纯洁性）**：保持不变——`openontology/dsl.py`、纯契约模块及全部 M1 领域模块 100% 零 ORM/DB/HTTP/IO 导入。
2. **Gate 2（M2 通用性）**：保持不变——零行业硬编码、零供应商标识、零 `overlay` 污染，必须通过虚构领域双本体分形盲测。
3. **Gate 3（唯一写入口 & 零事务内 IO）**：强化——`@action` 事务内禁止任何外部调用；`@query` 禁止任何 DB 写副作用；`invoke_external` 强制经过托管短发件箱与账本且支持 `dry_run` 回滚。
4. **Gate 4（信任与认知隔离）**：升级——`onto.require(AgentInterface)` 强制显式声明 `trust="organ" | "counterparty"`，并在 `runtime.bind(...)` 强校验适配器 `trust` 匹配；`ProvidedPort` 对外投影恒定 `ontologyAware=False`。
5. **Gate 5（安全膜与防侧信道）**：扩展至 `@query` 与全部投影层——`__masked_fields__ ∩ __indexed_fields__ = ∅`，`ReadContext`、GraphQL/OData 投影、以及异步 `WorkItem.rls_scope` 全面执行 RLS 与脱敏封锁。
6. **Gate 6（新增 · 入站分形治理完整性）**：
   - `ProvidedPort` **不得**直接暴露裸 `OSDK` 或任意字段 CRUD；
   - `ProvidedPort` 中每个 `readonly=True` 操作必须绑定 `@query` 或只读角色；每个 `readonly=False` 操作必须落入受控 `@action` 或入站 `WorkItem`；
   - 任何 `ProvidedPort` 必须显式声明入站 `actor_role`（严禁默认 `"admin"` 或 `unmasked=True`）。

---

## 8. 兼容性、迁移路径与分期实施计划

### 8.1 向后兼容映射（零破坏过渡）

| v2 现有写法 | v3 等价语义 | 兼容策略 |
| :--- | :--- | :--- |
| `@onto.service_interface class S(ServiceInterface)` | 定义纯 `S(ServiceInterface)` + `onto.require(S)` | 保留装饰器作为语法糖，默认等价 `require` |
| `@onto.agent_interface class A(AgentInterface): trust="organ"` | 定义纯 `A(AgentInterface)` + `onto.require(A, trust="organ")` | 保留读取类上 legacy `trust` 并在 `require` 未传时回退，同时发出 Deprecation 提示 |
| `@readonly` | `@op(mode="sync", readonly=True)` / `@skill(mode="sync", readonly=True)` | 永久保留为语义简写 |
| `onto.export_openapi()` / `export_agent_cards()` | 兼容代理到 `export_required_*()` | 保留旧方法避免破坏现有测试，新代码使用显式 `provided`/`required` 方法 |

### 8.2 分期实施路线（4 个独立可验收 Phase）

- **Phase 1：M2 内核补强与缺陷修复（低风险，零破坏）**
  - 文件：`openontology/dsl.py`, `openontology/runtime/{engine,osdk,adapters}.py`
  - 交付：`@query` + `ReadContext`、`Role` MRO 权限合并、`WorkItem.rls_scope`（修复 `OrganAdapter.submit_async_result` RLS 丢失）。
  - 验收：新增单测覆盖 `@query` 零账本写入、只读防改写拦截、异步审批带 `rls_tag` 结单、Role 继承合并。

- **Phase 2：纯契约化与 `require`/`provide` 分形端口**
  - 文件：`openontology/dsl.py`, `openontology/runtime/engine.py`, `openontology/mcp/{builder_tools,fde_tools}.py`
  - 交付：`@op(mode, readonly)`、`@skill(mode, readonly)`、`RequiredPort`、`ProvidedPort`、`WorkItem.for_port(...)`、Gate 6 静态校验、双本体分形端到端测试（`BuyerOnto.require(SupplyAgent, trust="counterparty") ⇄ SellerOnto.provide(SupplyAgent, ...)`）。
  - 验收：全部既有 v2 测试 100% 绿灯 + 新增双本体分形盲测通过。

- **Phase 3：Runtime 托管短发件箱与 Sync-to-Async 降级**
  - 文件：`openontology/runtime/{engine,osdk,adapters,runner}.py`, `openontology/mcp/m0_tools.py`
  - 交付：`sdk.invoke_external(...)` 三阶段托管短发件箱、`dry_run` 拦截、`Provided` 同步 A2A 的 `PENDING` 降级协议、M0 MCP 新增 `invoke_query` 与泛化 `call_readonly_port`。
  - 验收：用托管模式重写同步 `HelloWorldService` 场景验证零胶水 + 崩溃对账 + `dry_run` 不发真实调用。

- **Phase 4：可选符号投影层（独立模块 `openontology/projections/graphql.py`）**
  - 文件：独立可选依赖包（不污染 PIM 与核心 Runtime 零额外依赖）
  - 交付：从 M1 `Ontology` 自动生成只读 `Query` + `Provided @action` `Mutation` 的 GraphQL Schema，自动挂载每跳 RLS 与防侧信道守卫。

---

## 9. 已拍板决策（Accepted Decisions）

以下 3 项关键设计决策已在评审中确认，作为 Phase 1–3 实施规范：

1. **托管短发件箱存储模型 → 复用 `work_items` 表**：
   - 在 `WorkItem` 增加 `dispatch_mode: str = "explicit_async"`（可选值 `"explicit_async"` | `"managed_sync"`）与 `rls_scope: dict[str, str]` 字段，统一留痕所有外部副作用意图与回执，保持系统表极简。
2. **Provided 入站调用方的租户/RLS 绑定粒度 → PIM 仅声明映射键**：
   - 在 `onto.provide(..., rls_from_context=(...))` 中仅声明允许/必需映射的上下文键名，由 Runtime 入站网关从 JWT / mTLS / 调用上下文抽取并注入 `Actor.rls_tags`，保持 PIM 100% 与鉴权实现解耦。
3. **Sync-to-Async 降级超时预算归属 → 纯 Runtime 运维配置**：
   - 同步联结入站降级超时参数（如 `sync_agent_timeout_seconds`）仅配置在 `OntologyRuntime` / 入站调用器层面，保持 PIM 契约零时钟、零网络超时参数。
