# RFC-0010：分形同构 `WorldInstance` M2 元模型

- **编号**：RFC-0010
- **状态**：M2 架构规范（分形同构三接口模型）

---

## 1. 核心公理：唯一分形原语 `WorldInstance`

OpenOntology M2 中，一切自治主体（单库本体实例、多租户池化本体实例、真人/自然人、AI Agent、外部企业或外部系统）统一抽象为唯一可递归分解、可组合的原语——**`WorldInstance`**（不再引入多余的 `Principal` 概念）。

### 1.1 规范标识（`WorldRef`）

每个 `WorldInstance` 由唯一 URI 标识：

```text
world://<ontology_name>/<instance_id>
```

- `ontology_name` 与 `instance_id` 由 `world_uri` 唯一派生，禁止双份存储；
- 零实体极简叶子主体（如无独立本体库的本地人工账号）使用保留命名空间 `world://_local/<escaped_id>`；
- `kind`（`ontology` / `pooled_ontology` / `human` / `agent` / `object` / `remote`）**仅用于界面展示标签，严禁参与任何权限、RBAC 或 RLS 判定**（保证多态透明）。

### 1.2 自治主权边界

每个 `WorldInstance` 拥有独立的状态空间（`Entity` + `@invariant` + 内部事务 `TxContext`）：
- **内核非接口**：`Entity`、数据库表、`@invariant` 与域内私有 `Service` 属于世界内核，不对外暴露；
- **状态零穿透**：跨 `WorldInstance` 严禁共享数据库事务或直连对方底层表。

---

## 2. 三接口分形拓扑：对上 · 对下 · 对内

每个 `WorldInstance` 对外仅暴露 **三个正交接口面**，每个接口面按**符号主义（确定性 · 强 Schema）**与**联结主义（自主意图 · 神经）**正交切分：

| 接口面 | 拓扑语义（主权边界视角） | 符号主义（确定性规则 · 强 Schema） | 联结主义（自主意图 · 神经） | 是否建立 `WorldBinding` |
| :--- | :--- | :--- | :--- | :--- |
| **1. 对上（供给面 · `Provides`）** | **城墙向外暴露**：外部世界如何把**我**当作黑盒使用（零共享状态，仅暴露纯契约） | • **`ServiceInterface`**（由内部 `public Service` 实现或投影，点对点确定性表单/RPC）<br>• **`EventInterface` 发布端**（1 对 N 不可变领域事实广播） | • **`AgentInterface`**（由内部 `public Role` 实现或投影，对外多轮自然语言柜台 / 私聊 / A2A 接待，见 [RFC-0012](rfc_0012_public_role_counter_chat.md)） | 否（自身供给契约声明） |
| **2. 对下（依赖面 · `Requires`）** | **城墙向外伸手**：我依赖哪些外部主权世界（零共享状态，绝不授内部 OSDK） | • **`Service Slot`**（`onto.use(ServiceInterface)` + 幂等 Outbox RPC）<br>• **`Event Slot` 订阅端**（消费外部 `EventInterface` 事实流） | • **`Agent Slot`**（`onto.use(AgentInterface, trust="counterparty")` 单向 A2A / `WorkItem` 黑盒委托） | **是**（跨主权弱耦合绑定） |
| **3. 对内（进驻面 · `Inward`）** | **城墙向内开门**：开放受控内部工作面，接纳自治主体担任内部角色（共享本世界状态，严受 RBAC / RLS / 红线 / CRL 管制） | • 事务内纯函数策略 / 算法插件（普通本地 DI，非自治 `WorldInstance`，不建绑定） | • **`Role Slot`**（宿主反向授予本岗位受控 OSDK + `@sop` + `@objective`，严格非传递）<br>• **`Organ Slot`**（`trust="organ"`，授予内部 `WorkItem` 受信终端收件箱，不穿透全量查询） | **是**（仅限 `Role` / `Organ` 自治主体进驻，高敏强耦合） |

### 2.1 全宇宙仅有的两条合法组合边

基于上述三接口，任意复杂度的多世界系统均由以下两条递归边组合而成：

```mermaid
flowchart LR
  subgraph W1["WorldInstance A（宿主 / 消费方）"]
    A_IN["对内 Inward<br/>Role Slot / Organ Slot"]
    A_REQ["对下 Requires<br/>Service Slot / Agent Slot / Event Sub"]
  end

  subgraph W2["WorldInstance B（被依赖世界 / 供给方）"]
    B_PROV["对上 Provides<br/>ServiceInterface / AgentInterface / Event Pub"]
  end

  subgraph W3["WorldInstance C（自然人 / AI / 下级主体）"]
    C_PROV["对上 Provides<br/>能力契约 / 身份主体"]
  end

  A_REQ -->|"边 1：跨主权弱耦合<br/>A.Requires → B.Provides<br/>（零共享状态 · Outbox / A2A / Event）"| B_PROV
  C_PROV -->|"边 2：入驻强耦合<br/>C 进驻 A.Inward<br/>（A 反向授受控 OSDK / Mailbox · 严格非传递）"| A_IN
```

1. **跨主权边（弱耦合）**：`A.Requires（对下）` ──▶ `B.Provides（对上）`
   - `Service Slot` → `ServiceInterface`（点对点命令/查询，写操作经本地 Outbox 幂等投递；点对点异步回调由 `@webhook` 承接）；
   - `Event Sub` ← `Event Pub`（1 对 N 不可变事实流订阅，消费者各自维护独立偏移量）；
   - `Agent Slot` → `AgentInterface`（外部黑盒 A2A 委托，绝不授予内部 OSDK）。
2. **入驻边（强耦合）**：自治主体 `C` ──▶ 进驻 `A.Inward（Role Slot / Organ Slot）`
   - 宿主 `A` 反向为 `C` 铸造受控能力句柄（`Role` 获受控 OSDK + `@sop` + `@objective`；`Organ` 获受控内部 `WorkItem` 收件箱）；
   - **严格非传递性**：`C` 进驻 `B`、且 `B` 进驻 `A`，绝不推出 `C` 自动拥有 `A` 的权限。

---

## 3. 统一绑定生命周期与核心不变量（`WorldBinding`）

所有跨世界连线（`Requires` 与 `Inward` 的自治主体进驻）由一等协议对象 **`WorldBinding`** 统一治理，其状态机为：

```mermaid
stateDiagram-v2
  [*] --> pending: 发起绑定请求
  pending --> active: 对端明确接受回执
  pending --> revoked: 对端明确拒收 / 撤回
  active --> suspended: 临时暂停（可逆，错误码 ACTOR_DISABLED）
  suspended --> active: 恢复生效
  active --> revoked: 任一方解约 / 辞职 / 解聘（不可逆终态）
  suspended --> revoked: 终止绑定
  revoked --> [*]
```

### 五条不可违背的 M2 核心不变量

1. **握手先挂起、收执再激活**：宿主建立绑定一律先落 `pending`，收到对端明确接受回执后方转 `active`；若对端明确拒收，立即转终态，绝不提前放权。
2. **暂停可逆、解约终态**：`suspended`（对应可逆禁用 `ACTOR_DISABLED`）允许恢复；`revoked` 为不可逆终态（错误码 `BINDING_REVOKED`），重新合作必须签发新 `binding_id`。
3. **权威吊销表（CRL）零窗口撤权与防伪造**：
   - 绑定双方（`revoker ∈ {host_world_uri, bound_world_uri}`）均享有单边撤权主权；任何第三方伪造撤权一律拒止（`REVOCATION_UNAUTHORIZED`）；
   - 任一方写入权威吊销表（CRL）的同一时刻，宿主每次鉴权同步核验 CRL，旧会话/旧句柄**零空窗期**立即失效，且本地收权不再反向回调触发解约死循环。
4. **跨世界价值转移三态清算守恒**：
   - 跨主权写调用严格区分三态：**明确成功（`delivered`）**、**明确业务拒收（`definite_reject`）**、**超时/结果未知（`unknown_outcome`）**；
   - 仅在 `definite_reject` 时允许执行业务补偿冲正；`unknown_outcome` 严禁自动退款，必须保留在途状态并持原 `idempotency_key` 幂等重试直至终态。
5. **沙盘物理隔离**：
   - 单世界沙盘严禁读写或消费正式联邦通道；
   - 多世界联调采用静默锁快照的**配对联邦沙盘**（克隆隔离库 + 清除非沙盘世界物理路径），沙盘重置原子还原全部配对世界，对正式世界零污染。

---

## 4. 虚拟社会宿主（`WorldSociety`）与本体论注册表实例化

单世界模型无法自发形成跨主体联邦；所有自然人、法人/企业与公共制度机构必须注册在同一个 **虚拟社会（`WorldSociety`）** 容器中：

```text
【M1 本体论注册表（OntologyRegistry）】         【M0 虚拟社会（WorldSociety）】
  • 标准本体包（stdlib L1/L2）                     societies/<society_id>/
  • 工作区自定义本体                                 ├── society.json（社会元信息与实例清册）
                                                    ├── relay.sqlite3（全社会唯一中继与权威 CRL）
  ── 勾选 1 个或多个本体论 ──▶ 组合兼容性校验 ──▶      └── worlds/<instance_id>/
                                                         ├── brain.sqlite3（独立主权账本）
                                                         └── world_spec.json（实例化本体组合清单）
```

### 四条社会级组合原则

1. **类与实例严格分离**：`OntologyRegistry` 存放 M1 本体论蓝图（可被反复实例化）；同一本体论可在同一虚拟社会中实例化出任意多份彼此主权隔离的 `WorldInstance`（通过规范 `world://<ontology_name>/<instance_id>` 唯一区分）。
2. **单选与多选组合实例化**：
   - 勾选 **1 个**带运行态装配的本体论时，直接注入社会 `instance_id`、独立 `brain.sqlite3` 与社会唯一 `relay.sqlite3` 实例化；
   - 勾选 **多个**本体论时，先经菱形安全 `Ontology(..., extends=...)` 做确定性冲突校验（重名实体/服务/岗位即时拦截），校验通过后铸造复合世界实例；尚未在社会中找到供给方的对下 `Requires` 插槽必须诚实标明「待接线」。
3. **零配置自动互联**：同一虚拟社会内启动的任意世界自动共享该社会唯一 `relay.sqlite3`（公开名片、跨世界 `WorldBinding`、权威 CRL 与消息/事件流），无需人工配置环境变量或手工拼装路径。
4. **社会工作台主权零穿透**：第 0 层「虚拟社会工作台」负责主体注册、从注册表实例化新世界、跨世界绑定总览与一键进入各世界工作台；社会工作台**仅读取公开非敏感名片与绑定元数据，严禁穿透访问任何自然人私产或企业内部账本**。

