# RFC-0002: OpenOntology M2 元模型收敛——`Service` 一等公民与 `public`/`implements` 边界语义（v4）

- **状态**: Accepted（已审定拍板，替代 [RFC-0001](../archive/rfc_0001_m2_v3_evolution.md)，按 Phase 1 → Phase 3 收敛重构代码、[architecture.md](../architecture.md) 与 Skills）
- **取代范围**: 修正并替代 RFC-0001 中引入的 `ProvidedPort`、`RequiredPort`、独立 `@query` 原语、`Role.allowed_queries` 及 `WorkItem.dispatch_mode`
- **影响范围**: `openontology/dsl.py`, `openontology/__init__.py`, `openontology/runtime/{engine,osdk,adapters,runner,gateway}.py`, `openontology/mcp/{builder_tools,fde_tools,m0_tools}.py`, `architecture.md`, `skills/*/SKILL.md`

---

## 1. 第一性原理与设计动机（First Principles）

### 1.1 人类与组织协作的两种基本形态

现实世界的组织协作天然存在两类不可混同的耦合方式：

1. **强耦合协作（共享状态 · 本地 ACID 自治域）**
   在同一个自治本体（`Ontology`）内部，多个事物共享状态、共享事务边界、受同一套全局 `@invariant` 同步约束。例如：订单、库存、客户授信在同一大脑内原子变更。承载这一形态的一等公民是 **`Entity`**。
2. **弱耦合协作（不共享状态 · 类 Actor 契约边界）**
   跨部门、跨公司、或跨异构系统之间**不共享内存与数据库状态**，只通过确定性接口或自主代理契约协作（类似 Actor 模型）：
   - **确定性符号主体**：**`Service`**（实现/公开 **`ServiceInterface`**）——对外隐藏内部实体结构，按确定性逻辑编排内部实体或计算只读派生结果；
   - **自主联结主体**：**`Role`**（实现/公开 **`AgentInterface`**）——按自然语言 `@sop` 自主决策、调用受控动作与服务，或与其他主体协商。

> **正交的异步机制：`WorkItem`**
> 耦合方式（强耦合 vs 弱耦合）与执行时序（同步 vs 异步）相互正交。**`WorkItem`**（本身是受治理的内置 `Entity`）纯粹是**异步协作载体**，与强耦合还是弱耦合无关：既可用于同一本体内强耦合 `Role` 之间的异步交接/审批，也可用于跨本体或外部契约的异步任务派发与回执；反过来，弱耦合的 `ServiceInterface` 调用也可以完全同步完成，无需经过 `WorkItem`。

### 1.2 为什么必须替代 RFC-0001（v3）？

回顾 [RFC-0001](../archive/rfc_0001_m2_v3_evolution.md)，其想要解决的问题（跨本体分形对接、跨实体只读派生、减少同步外部调用样板）都是真实的，但**在元模型层引入了四个偏离本体论本质的技术杂质**：

| RFC-0001 中的技术杂质 | 根因诊断 | RFC-0002 的本质解法 |
| :--- | :--- | :--- |
| **`ProvidedPort`**（含 `bindings`、`actor_role`、`entry_role`、`readonly_role`、`rls_from_context`） | 把 API 网关路由表和 JWT→RLS 鉴权配置塞进了 M2；实质是缺少 `Service` 一等公民与语言级可见性语义后的胶水补丁 | 拆回两层：**“什么对外公开”** 用 M2 原生的 **`public` / `implements`**（`Service` / `Role`）；**“外部请求怎么鉴权、映射 RLS、超时降级”** 归还给 **Runtime Gateway** |
| **`RequiredPort`** & `WorkItem.for_port(...)` | UML/SCA 组件连线外壳，不是领域概念；导致 `Ontology` 并存两套重叠注册表 | 删除 `RequiredPort` 类；外部依赖回归 `Ontology` 到 `ServiceInterface` / `AgentInterface` 的直接引用边（`trust` 挂在协作关系边上） |
| **独立 `@query` 原语** & `Role.allowed_queries` | 引入了 CQRS（Command/Query）工程味；且底层 `Entity` 已有 RLS + 脱敏膜，额外维护一套读权限矩阵叠床架屋 | 跨实体确定性只读计算回归 **`Service`** 上的 `@op(readonly=True)`；读权限自动继承调用方在底层 `Entity` 上的 RLS 与脱敏安全膜 |
| **`WorkItem.dispatch_mode`** & `@op(mode="sync"\|"async")` | 把发件箱调度实现细节和 HTTP `200`/`202` 传输语义泄漏进 PIM | `WorkItem` 回归纯领域协作单；托管短发件箱状态收进 Runtime 内部表 `ontology_outbox`；同步/异步降级归 Runtime Gateway 与投影层 |

> **核心顿悟**：以前担心引入内部 `Service` 会像 Spring/Java 一样把 `Entity` 掏空成贫血模型。但在 OpenOntology 中，**`Entity` 拥有状态机、单实体 `@action` 与全局 `@invariant`，且 Runtime 物理禁止绕过治理边界改状态**；因此 `Service` 不会掏空 `Entity`，反而彻底消解了散落顶层 `def @action`、独立 `@query` 与 `ProvidedPort` 三处结构性畸形。

---

## 2. 终极极简 M2 元模型（Pure PIM）

收敛后的 M2 只有 **7 个清晰、正交的纯领域概念**（1 个自治容器 + 1 个共享状态核心 + 2 个对偶内部主体 + 2 个对偶弱耦合契约 + 1 个内置异步载体），零端口、零网关路由、零传输协议概念：

```mermaid
classDiagram
    direction TB

    class Ontology {
        <<自治边界 · 强耦合域>>
        +str name
        +@invariant global_rules
    }

    class Entity {
        <<强耦合 · 共享状态>>
        +fields : Value
        +refs : Ref~T~
        +transitions
        +@action
    }

    class Service {
        <<符号主体 · 确定性>>
        +bool public
        +@op
    }

    class Role {
        <<联结主体 · 自主决策>>
        +bool public
        +allowed_actions
        +can_delegate_to
        +@sop
    }

    class WorkItem {
        <<异步协作载体 · Entity>>
        +from_actor
        +to_target
        +summary
        +payload
        +status
    }

    class ServiceInterface {
        <<弱耦合契约 · 符号>>
        +@op
    }

    class AgentInterface {
        <<弱耦合契约 · 联结>>
        +@skill
    }

    Ontology o-- "0..*" Ontology : extends
    Ontology *-- "1..*" Entity
    Ontology *-- "0..*" Service
    Ontology *-- "0..*" Role
    Ontology o-- "0..*" ServiceInterface : uses
    Ontology o-- "0..*" AgentInterface : collaborates (organ / counterparty)

    Entity <|-- WorkItem
    Service ..|> ServiceInterface : public / implements
    Role ..|> AgentInterface : public / implements

    Service ..> Entity : orchestrates @action / reads
    Role ..> Entity : invokes @action
    Role ..> Service : calls
    Role ..> Role : delegates

    WorkItem ..> Role : notifies
    WorkItem ..> ServiceInterface : dispatches
    WorkItem ..> AgentInterface : dispatches
```

### 2.1 正交对称矩阵

| 维度 | **符号主义（Symbolic · 确定性）** | **联结主义（Connectionist · 自主决策）** |
| :--- | :--- | :--- |
| **共享状态内核（强耦合）** | **`Entity`**（属性 + `Value` + `Ref[T]` + FSM + 单实体 `@action`）+ 全局 **`@invariant`** | —（联结主义不直接拥有持久状态，只经受控动作驱动符号世界） |
| **内部主体（弱耦合实现者）** | **`Service`**（跨实体确定性编排 + 只读派生 `@op(readonly=True)`；`public` 或 `implements` 即对外暴露） | **`Role`**（`@sop` 意图与规程 + 权限边界 `allowed_actions` / `can_delegate_to`；`public` 或 `implements` 即对外暴露） |
| **弱耦合契约（跨边界接口）** | **`ServiceInterface`**（方向无关的确定性契约；投影为 OpenAPI 3.1） | **`AgentInterface`**（方向无关的自主代理契约；投影为 A2A Agent Card；引用边声明 `trust`） |

---

## 3. 各原语精确语义与职责边界

### 3.1 `Entity`（强耦合 · 共享状态）
- 承载客观事物的持久状态、值对象 `Value`、强类型关系 `Ref[T]`、显式状态机 `__transitions__`、脱敏字段 `__masked_fields__` 与 RLS 标签 `__rls_fields__`。
- **单实体行为留在 `Entity`**：只涉及本实体状态变迁与局部规则的动作（如 `SalesOrder.confirm()`、`SalesOrder.cancel()`）继续写成实体上的 `@action` 方法，保持充血模型。
- **永不直接跨越弱耦合边界**：外部调用者永远看不到本体的内部 `Entity` 类或其 `Ref[T]` 引用。

### 3.2 `Service`（一等公民 · 符号主体）
- 承载**不归属于单个实体**的确定性逻辑，以及本本体向弱耦合外部世界暴露的确定性能力门面：
  1. **跨实体原子写操作（`@op` / `@op(readonly=False)`）**：接收 `tx: TxContext`，在单笔本地 ACID 事务中协调多个 `Entity`（优先调用实体的 `@action`）、新建实体或签发 `WorkItem`，受全局 `@invariant` 与不可变 `ontology_ledger` 兜底；需要显式权限（`roles=(...)` 或被 `Role.allowed_actions` 授权）。
  2. **确定性只读派生/查询（`@op(readonly=True)`）**：接收 `tx: ReadContext`，在只读快照视图上执行跨实体计算（如“可用授信余额”、“库存汇总”），**不开启写事务、不写入 `ontology_ledger`**，自动继承调用方在底层 `Entity` 上的 RLS 下推与 `__masked_fields__` 防侧信道封锁，若代码试图篡改托管对象立即抛 `GovernanceViolationError`。
- **可见性与契约实现（零 `ProvidedPort`）**：
  - 默认 `public: ClassVar[bool] = False`（本体内部私有服务，供内部 `Role` 与其他 `Service` 调用）。
  - **隐式公开**（类似 Java `public class`）：设置 `public = True`，该 `Service` 的所有 `@op` 自动构成一个对外可见的 `ServiceInterface`（自动可投影为 OpenAPI 3.1）。
  - **显式实现共享契约**（类似 Java `implements`）：继承纯契约类 `class WarehouseService(Service, InventoryContract):`，自动视为 `public = True`，编译期强制校验全部 `@op` 名称、参数与 `readonly` 语义完全对齐。
- **跨边界数据纯洁性约束（Gate 6）**：
  - `public` `Service` 的 `@op` 入参和返回值**只能是基础类型、集合或不可变 `Value`**，编译期禁止直接接收或返回内部 `Entity` 类或 `Ref[T]`，从源头杜绝内部表结构泄漏。

### 3.3 `Role`（一等公民 · 联结主体）
- 承载组织内的岗位主体：`allowed_actions`（授权可调用的 `Entity.@action` 与非只读 `Service.@op`，沿 MRO 自动合并，支持 `__inherit_permissions__ = False` 显式收权）、`can_delegate_to`（同样沿 MRO 合并）与自然语言 `@sop`。
- **读权限统一**：`Role` 调用任何 `Service.@op(readonly=True)` 或 OSDK 对象图查询时，权限完全由底层 `Entity` 的 RLS 与 `__masked_fields__` 安全膜自动兜底，**不再维护冗余的 `allowed_queries`**。
- **可见性与契约实现（零 `ProvidedPort`）**：
  - 默认 `public: ClassVar[bool] = False`（内部后台岗位，对外不可见）。
  - **隐式公开**：设置 `public = True`，该 `Role` 的公开 `@sop` 自动投影为对外的 `AgentInterface`（A2A Agent Card，且 `ontologyAware: false`）。
  - **显式实现共享契约**：继承纯契约类 `class SalesDesk(Role, SupplyAgent):`，自动视为 `public = True`，编译期校验 `SupplyAgent` 声明的每个 `@skill` 均有对应 `@sop` 承接。

### 3.4 `ServiceInterface` 与 `AgentInterface`（方向无关、信任无关的纯契约）
- 独立于任何特定 `Ontology` 定义，可被多方共享导入，**不携带 `trust`，也不包含 HTTP 状态码或网关路由配置**。
- `ServiceInterface` 声明确定性操作 `@op(readonly=True | False)`（`@readonly` 保留为 `@op(readonly=True)` 简写）。
- `AgentInterface` 声明联结技能 `@skill(readonly=True | False, input_modes=..., output_modes=...)` 与 `protocol`。
- **作为外部依赖引用**：本本体通过 `onto.use(...)` 声明需要协作的外部契约（内部记录为关系边，不引入 `RequiredPort` 概念）：
  - `onto.use(InventoryContract)`（或指定 `alias="EastWarehouse"` 以挂载多个同契约实例）；
  - `onto.use(SupplyAgent, trust="counterparty", alias="MainSupplier")`——引用外部 `AgentInterface` 时，**必须在协作关系边显式声明 `trust="organ" | "counterparty"`**（Gate 4）。

### 3.5 `WorkItem`（异步协作载体 · 内置 `Entity`）
- 与强耦合/弱耦合无关，纯粹承载**异步**任务交接、审批挂起与回执（既可用于同本体内部 `Role` 间异步派单，也可用于跨边界异步派发给 `ServiceInterface` / `AgentInterface`）。
- 保持极简纯领域字段：`item_id`, `from_role`, `to_target`, `operation`, `summary`, `payload`, `status`, `rls_scope`, `resolution`, `result_payload`, `created_at`。
- **不再包含 `dispatch_mode`**，也不包含端口工厂耦合；异步结单时继续利用 `rls_scope` 保留最小权限 RLS 上下文（保留 RFC-0001 对异步人类审批丢 RLS 缺陷的修复）。

### 3.6 `Entity` vs `Service` 防贫血分工准则
为防止 `Service` 被滥用为传统 Spring 贫血脚本，明确以下建模红线：
1. **单实体状态机与属性约束必须留在 `Entity`**（`order.confirm()`、`order.ship()`）；不得编写只改单个实体单个字段的透传型 `Service`（如 `OrderService.set_status`）。
2. **`Service` 只做三件事**：跨实体原子编排、跨实体确定性只读派生、面向外部调用者的弱耦合契约封装。
3. **Runtime 物理守门**：`Service` 中的写操作与 `Entity.@action` 共享同一套事务引擎、状态机守卫、全局 `@invariant` 与不可变账本，物理上不可能绕过实体约束破坏数据一致性。

### 3.7 明确的 Non-Goals：为什么第三层不设联结主义的 `Document` / `Memory` 原语？
1. **对称性在状态真源层必然破缺**：前两层（契约 `ServiceInterface` ↔ `AgentInterface`、主体 `Service` ↔ `Role`）描述执行与决策范式，天然对称；但第三层描述的是**唯一事实真源（Single Source of Truth）**。`Service` 与 `Role` 必须共同观测并驱动**同一个受治理的 `Entity` 世界**，绝不能让联结主义单独拥有一套不受事务、`@action` 与账本约束的“第二套状态库”。
2. **自然语言文档本身就是 `Entity`**：制度手册、合同全文、病历、判例等同样需要版本状态机、审批发布 `@action`、RLS 隔离、脱敏、审计账本以及 `Ref[Entity]` 关联——它们天然就是带文本字段的 `Entity`（如 `PolicyDocument(Entity)`）。
3. **语义检索（RAG）是索引/查询机制而非新原语**：轻量化场景可在 `Entity` 文本字段与 OSDK 查询层叠加语义索引（继续受 RLS 与 Gate 5 防脱敏侧信道约束）；重型企业知识库则直接声明为只读 `ServiceInterface` 接入。

---

## 4. 纯 PIM DSL 范例（分形双本体端到端）

下面的完整示例展示：**零 `ProvidedPort`、零 `RequiredPort`、零独立 `@query`、零网关/JWT 杂质**，买卖双方共享同一份纯契约实现分形对接：

```python
from __future__ import annotations
from typing import ClassVar
from openontology import (
    AgentInterface, Entity, InvariantError, Ontology, ReadContext,
    Role, Service, ServiceInterface, TxContext, Value, WorkItem,
    action, field, op, skill, sop,
)

# =====================================================================
# 0. 共享弱耦合契约（方向无关、信任无关、可独立成包）
# =====================================================================
class StockView(Value):
    sku: str
    available: int


class ReservationReceipt(Value):
    reservation_id: str
    sku: str
    qty: int


class InventoryContract(ServiceInterface):
    """确定性库存服务契约（投影为 OpenAPI 3.1）。"""

    @op(readonly=True)
    def check_stock(self, sku: str) -> StockView: ...

    @op
    def reserve_stock(self, sku: str, qty: int) -> ReservationReceipt: ...


class SupplyAgent(AgentInterface):
    """供应链自主协商契约（投影为 A2A Agent Card，不含 trust）。"""

    protocol = "open-ontology-rea-waist/v1"

    @skill(readonly=True, input_modes=("text",), output_modes=("text",))
    def consult_lead_time(self) -> str: ...

    @skill(input_modes=("rea_offer",), output_modes=("rea_acceptance", "rea_rejection"))
    def negotiate_quote(self) -> str: ...


# =====================================================================
# 1. 卖方自治本体：用 Service / Role 直接 implements 公开契约
# =====================================================================
seller = Ontology("seller_corp")


@seller.entity
class SkuStock(Entity):
    sku: str = field(primary_key=True)
    tenant_id: str = field(rls_tag=True, index=True)
    available: int = 0
    reserved: int = 0

    @action(roles=("WarehouseService", "SalesDesk"))
    def hold(self, *, qty: int) -> None:
        if qty <= 0 or qty > self.available:
            raise InvariantError(f"Insufficient stock for {self.sku}", code="OUT_OF_STOCK")
        self.available -= qty
        self.reserved += qty


@seller.invariant(code="NON_NEGATIVE_STOCK")
def stock_never_negative(tx: TxContext) -> None:
    for item in tx.query(SkuStock):
        if item.available < 0 or item.reserved < 0:
            raise InvariantError(f"Negative stock on {item.sku}", code="NON_NEGATIVE_STOCK")


@seller.service
class WarehouseService(Service, InventoryContract):
    """实现 InventoryContract（自动 public=True）；对外隐藏 SkuStock 实体。"""

    @op(readonly=True)
    def check_stock(self, tx: ReadContext, sku: str) -> StockView:
        item = tx.require(SkuStock, sku)
        return StockView(sku=item.sku, available=item.available)

    @op(roles=("ExternalPartner", "SalesDesk"))
    def reserve_stock(self, tx: TxContext, sku: str, qty: int) -> ReservationReceipt:
        item = tx.require(SkuStock, sku)
        item.hold(qty=qty)  # 复用 Entity 充血行为，不绕过实体规则
        return ReservationReceipt(reservation_id=f"RES-{sku}-{qty}", sku=sku, qty=qty)


@seller.role
class SalesDesk(Role, SupplyAgent):
    """实现 SupplyAgent（自动 public=True）；对外零暴露内部 Entity 与 OSDK。"""

    allowed_actions = (SkuStock.hold, WarehouseService.reserve_stock, WorkItem.complete)

    @sop(implements="consult_lead_time")
    def answer_lead_time(self) -> str:
        """查询当前库存状态并回复标准交期，不产生写副作用。"""

    @sop(implements="negotiate_quote")
    def handle_negotiation(self) -> str:
        """评估买方要约，通过 WarehouseService 锁库并回复接受或反要约。"""


# =====================================================================
# 2. 买方自治本体：直接 use 外部契约，在协作边声明 trust
# =====================================================================
buyer = Ontology("buyer_corp")
buyer.use(InventoryContract, alias="MainWarehouse")
buyer.use(SupplyAgent, trust="counterparty", alias="MainSupplier")


@buyer.entity
class PurchaseOrder(Entity):
    po_id: str = field(primary_key=True)
    sku: str
    qty: int
    status: str = "draft"
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "draft": ("requested", "cancelled"),
        "requested": ("confirmed", "rejected"),
        "confirmed": (),
        "rejected": (),
        "cancelled": (),
    }

    @action(roles=("ProcurementRole",))
    def submit_request(self) -> None:
        self.status = "requested"


@buyer.service
class ProcurementService(Service):
    """内部私有 Service（public=False），编排买方跨实体下单与异步发件箱。"""

    @op(roles=("ProcurementRole",))
    def request_supplier_quote(self, tx: TxContext, po_id: str) -> None:
        po = tx.require(PurchaseOrder, po_id)
        po.submit_request()
        tx.add(
            WorkItem(
                item_id=f"WI-{po.po_id}",
                from_role=tx.actor.role,
                to_target="MainSupplier",
                operation="negotiate_quote",
                summary=f"Negotiate quote for {po.qty} x {po.sku}",
                payload={"po_id": po.po_id, "sku": po.sku, "qty": po.qty},
            )
        )


@buyer.role
class ProcurementRole(Role):
    allowed_actions = (PurchaseOrder.submit_request, ProcurementService.request_supplier_quote, WorkItem.complete)

    @sop(trigger="收到采购需求")
    def procure(self) -> str:
        """先调用 MainWarehouse.check_stock 只读查库存，再通过 ProcurementService 向 MainSupplier 发起询价。"""
```

---

## 5. 严格三层分离：Runtime Gateway 与投影层（零污染 M2）

M2 只回答 **“哪些 `Service` / `Role` 对外公开（`public` / `implements`）”**；所有接入协议、身份鉴权、RLS 上下文抽取、发件箱调度与超时降级全部留在 **Runtime（Layer B）与投影层（Layer C）**：

```text
Layer A: 真源层（M2 PIM · openontology.dsl）
  仅含：Ontology, Entity(+@action/+@invariant), Service(+@op), Role(+@sop),
       WorkItem, ServiceInterface, AgentInterface, public / implements / use

Layer B: 治理核（PSM · openontology.runtime）
  1. OntologyRuntime：SQLAlchemy 2.0 映射、ACID 事务、FSM、@invariant、不可变账本、
     只读快照（ReadContext）、Post-Commit 推送总线、内部短发件箱表（ontology_outbox）
  2. OSDK：Actor 安全膜、ObjectSet 查询、Entity.@action 与 Service.@op 统一调用、
     事务外托管同步出站调用（sdk.invoke_external）、只读外部端口查询（sdk.call_readonly）
  3. RuntimeGateway（入站暴露装配器 · AI-FDE 职责）：
     - 仅允许路由到本体中 public=True 的 Service 或 Role；
     - 强制要求将外部请求上下文映射为非 admin 的受控 Actor + rls_tags；
     - 承接同步联结请求的超时运维配置（sync_agent_timeout_seconds）与 202 PENDING 降级；
     - 外部协议适配（HTTP/FastAPI、A2A Server、MCP Server）只需薄包装 RuntimeGateway。

Layer C: 投影层（Deterministic Projections）
  - public Service / ServiceInterface  → OpenAPI 3.1（readonly=True 为 GET/200，写操作为 POST/200 或异步 202）
  - public Role / AgentInterface       → A2A Agent Card（恒定 ontologyAware: false，不含 trust）
  - Role 权限视野                      → MCP Tools / 可选只读 GraphQL 投影
```

### 5.1 RuntimeGateway 装配范例（AI-FDE 层，不在 domain.py 中）

```python
from openontology.runtime import Actor, RuntimeGateway

gateway = RuntimeGateway(
    seller_runtime,
    resolve_actor=lambda req_ctx: Actor(
        actor_id=req_ctx["client_id"],
        role="ExternalPartner",                        # Gate 6: 严禁 admin
        rls_tags={"tenant_id": req_ctx["tenant_id"]},  # 鉴权上下文映射留在 Runtime
    ),
    sync_agent_timeout_seconds=10.0,                   # 纯运维参数，零污染 M2
)

# 只能调用 public=True 的 Service / Role；私有 Service/Role 直接拒绝（PUBLIC_BOUNDARY_REQUIRED）
res = gateway.invoke_service(
    WarehouseService,
    "reserve_stock",
    params={"sku": "SKU-1", "qty": 5},
    request_context={"client_id": "buyer-01", "tenant_id": "T-A"},
)
```

---

## 6. 不可妥协的工程门禁（Architectural Gates v4）

1. **Gate 1（PIM 绝对纯洁性）**：`openontology/dsl.py`、`openontology/__init__.py` 及全部 M1 领域模块 100% 零 `sqlalchemy` / DB / HTTP / IO 导入，且零网关路由/鉴权/传输协议配置污染。
2. **Gate 2（M2 通用性）**：零行业硬编码、零供应商标识、零 `overlay` 污染，必须通过虚构领域双本体分形盲测。
3. **Gate 3（唯一受控写入口 & 零事务内 IO）**：
   - 一切状态变更必须经 `Entity.@action` 或 `Service.@op(readonly=False)` + 本地 ACID 事务 + FSM + 全局 `@invariant` + 不可变账本；
   - `Service.@op(readonly=True)` 禁止任何写副作用且零账本污染；
   - 严禁在写事务内发起外部网络调用；事务外托管同步出站通过 Runtime 内部 `ontology_outbox` 表保证账本、幂等键与 `dry_run` 回滚，不污染 `WorkItem`。
4. **Gate 4（信任与认知隔离）**：
   - `onto.use(AgentInterface, trust=...)` 强制在协作关系边显式声明 `trust="organ" | "counterparty"`，并在 `runtime.bind()` 强校验适配器 `trust` 对齐；
   - `public Role` 对外投影恒定 `ontologyAware=False`；外部契约永远拿不到裸 `OSDK`。
5. **Gate 5（安全膜与防侧信道）**：`__masked_fields__ ∩ __indexed_fields__ = ∅`；`ObjectSet`、`Service.@op(readonly=True)`、`WorkItem.rls_scope` 与所有投影层全面强制 RLS 下推与脱敏封锁。
6. **Gate 6（公开边界与封装完整性）**：
   - `public Service` 的 `@op` 入参/返回值仅允许基础类型、集合与不可变 `Value`，编译期禁止暴露内部 `Entity` 或 `Ref[T]`；
   - 显式继承 `ServiceInterface` / `AgentInterface` 的 `Service` / `Role` 在编译期强制校验全部契约方法/技能签名完整；
   - `RuntimeGateway` 仅允许暴露 `public=True` 的 `Service` / `Role`，严禁解析出 `role="admin"` 或 `unmasked=True`。

---

## 7. 向后兼容与分阶段收敛计划（从当前仓库 v3 → v4）

### 7.1 兼容与清理对照表

| 当前仓库（v2/v3）用法 | v4 收敛目标 | 迁移策略 |
| :--- | :--- | :--- |
| `@onto.action`（跨实体顶层函数） | `@onto.service` 下的 `Service.@op` | 保留兼容期语法糖（底层收敛为默认内部 `Service` 或同构 `ActionSpec`），新模型统一用 `Service` |
| `@onto.query` & `Role.allowed_queries` | `Service.@op(readonly=True)` | 删除独立 `@query` 与 `allowed_queries`（重构期内平滑迁移测试） |
| `onto.provide(...)` & `ProvidedPort` | `Service(public=True)` / `class Impl(Service, Contract)` + `RuntimeGateway` | 删除 `ProvidedPort` 与 `onto.provide(...)` |
| `onto.require(...)` & `RequiredPort` | `onto.use(Contract, trust=..., alias=...)` | 删除 `RequiredPort`；旧 `@onto.service_interface` / `@onto.agent_interface` 保留作为 `onto.use(...)` 简写兼容 v2 示例 |
| `WorkItem.dispatch_mode` & `WorkItem.for_port` | 纯领域 `WorkItem` + Runtime 内部 `ontology_outbox` 表 | 从 `WorkItem` 移除 `dispatch_mode` 与 `for_port` |

### 7.2 实施阶段（待本 RFC 审定后执行）

- **Phase 1：M2 内核收敛（`dsl.py`）**
  - 引入 `Service` 一等公民、`public` / `implements` 语义、`onto.service`、`onto.use`、Gate 6 编译期校验（含禁止 `public Service` 暴露 `Entity`/`Ref[T]`、契约签名完整校验）。
  - 移除 `ProvidedPort`、`RequiredPort`、独立 `@query` / `QuerySpec`、`Role.allowed_queries`、`WorkItem.dispatch_mode` / `WorkItem.for_port`。
- **Phase 2：Runtime 与 `RuntimeGateway` 收敛（`openontology/runtime/`）**
  - `OntologyRuntime` / `OSDK` 支持调用 `Service.@op`（写操作走 ACID+账本+授权，只读操作走 `ReadContext` 零账本+RLS 兜底）。
  - 新增 `RuntimeGateway`（接管原 `runtime.invoke_provided`，负责 `public` 边界检查、`resolve_actor` RLS 映射与同步联结 `202 PENDING` 降级）。
  - 将托管同步短发件箱从 `work_items` 表拆至 Runtime 内部系统表 `ontology_outbox`，还原 `WorkItem` 纯洁性。
- **Phase 3：投影层、MCP、文档与示例同步**
  - 更新 OpenAPI / A2A Card 导出（按 `public Service` / `public Role` 导出对外契约，按 `onto.use` 导出依赖契约）。
  - 同步 `openontology/mcp/{builder_tools,fde_tools,m0_tools,_m0_worker}.py`、[architecture.md](../architecture.md)、`skills/{builder,fde,run,team}/SKILL.md`。
  - 重写 v3 测试为 v4 测试套件并全量回归（保持全部既有 v2 领域示例 100% 绿灯），落地一个干净的 v4 分形双本体示例。
