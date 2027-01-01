# RFC-0011：统一契约 `Contract` 与统一函数声明 `@fn`

- **状态**：Draft（草案，待审；本 RFC 定稿前不改任何代码）
- **前置**：[RFC-0002](rfc_0002_v4_clean_metamodel.md)（`Service` / `Role` / 双契约元模型）、[RFC-0010](rfc_0010_fractal_world_instance.md)（分形 `WorldInstance` 三接口面）
- **取代范围**：`ServiceInterface` 与 `AgentInterface` 两个契约概念合并为 `Contract`；`@op`、`@skill`、`@sop` 三个函数声明合并为 `@fn`。旧名保留为薄别名，**不退役**
- **不取代**：`Entity` / `@action` / `@invariant` / `WorkItem` / `Service` / `Role` / `@webhook` / `@objective`
- **影响范围**：`openontology/{dsl,dsl_contract(新),__init__}.py`，`openontology/runtime/{engine,bindings,adapters,osdk,gateway,_tx_context}.py`，`openontology/federation/{contracts,registry}.py`，`openontology/mcp/*`（第二阶段），`tests/test_architecture_boundaries.py`，`architecture.md`，插件 Skills 与规则

---

## 1. 动机

### 1.1 第一性原理：一切主体都是"带能力参数的高阶函数"

把符号主义与联结主义的区别抽象掉，M2 里所有弱耦合主体的类型都是同一个：

```text
f : Cap → In → Eff[S, Out]

S    = fold(Ledger)                       世界状态，唯一真源（只有 Entity 持有）
δ    : S × Args ⇀ S,  要求 I(S′)            原子转移（Entity.@action），受红线 I 约束
Cap  = ⟨ π_actor : S → S_view , {δ_a} ⟩     能力（OSDK）：带 RLS/脱敏的视图 + 允许调用的 δ 子集
Eff  = S → (S × Out × [Effect])            效应：对外调用以数据形式进入发件箱，COMMIT 后解释执行
```

`Service.@op`、`Role.@sop`、外部 `ServiceInterface.@op`、外部 `AgentInterface.@skill` 只是**函数体不同**（确定性代码 / LLM 策略 / 外部黑盒），类型签名相同。现在的元模型用两个契约类、三个装饰器表达"同一种东西的不同函数体"，属于概念冗余。

### 1.2 现状摸底：分叉比想象的浅

| 维度 | 现状 | 结论 |
| :--- | :--- | :--- |
| 调用方式 | `invoke_external` / `call_readonly` 两类契约都支持同步；`WorkItem` 也可派给 `ServiceInterface`（`engine.py` 约 L2037、L2196–L2265） | **调用方式已不由契约种类决定** |
| 适配器协议 | `ServiceAdapter` / `AgentAdapter` / `OrganAdapter` / `CounterpartyAdapter` / `SandboxAdapterGuard` 都实现 `attach_spec` + `invoke_readonly` + `handle_work_item` | **适配器协议已事实统一** |
| 签名 | `@op` 编译出 pydantic 入参模型与返回类型；`@skill` 只有 `input_modes` / `output_modes`，**Python 形参被丢弃**（如 `fiscal_grant`、`erp_mm` 中带 `summary: str, detail: dict` 的 skill） | 合并后自主函数**首次获得强签名** |
| 分类方式 | 内核约 150 处 `if name in service_interfaces … elif name in agent_interfaces`，约 35 个文件，大半在蓝图视图与 MCP | 真正的改造成本在这里 |
| `@sop` | 只出现在 `Role` 上，是**实现**；靠 `implements=` 或同名绑定到 skill；示例中全部是 `(self)` 零形参 | 与 `@op` / `@skill` 不在同一层，需要单独定义语义 |

---

## 2. 术语与公理

- **A1 宿主决定函数体**：`@fn` 写在哪个类上决定它是什么——`Contract` 上是**签名**，`Service` 上是**确定性实现**，`Role` 上是**自然语言实现**（LLM 策略）。
- **A2 自主性是函数级属性**：契约上的每个函数各自声明 `autonomous`（确定性调用 vs 自主委托）。它决定投影格式与 `trust` 要求，不决定能否异步。
- **A3 能力绑定由宿主决定，不在声明里**：`Service` 的能力是**调用方注入的参数**（`TxContext` / `ReadContext`），`Role` 的能力是**定义时固定的闭包**（`allowed_actions`）。本 RFC 不改变这一点。
- **A4 不新增状态**：`Contract` 与 `@fn` 不持有任何状态；状态仍只在 `Entity`。

---

## 3. 规范

### 3.1 `Contract`

```python
class Contract:
    protocol: ClassVar[str] = "a2a/v1"          # 仅对含自主函数的契约有意义
    __oo_default_autonomous__: ClassVar[bool] = False
    __oo_implicit_fns__: ClassVar[bool] = True  # 未装饰的公开方法是否视为确定性函数
```

- 契约是**纯签名集合**，零状态、零实现、零运行态依赖（Gate 1）。
- 方向无关、信任无关：同一个契约既可被内部 `Service` / `Role` 实现（`implements`），也可经 `onto.use(...)` 作为外部依赖。
- 编译产物 `ContractSpec(name, cls, description, protocol, trust, functions: dict[str, FnSpec])`。

### 3.2 `@fn`

```python
def fn(
    func=None, *,
    autonomous: bool | None = None,       # 仅 Contract 上可写；None = 取宿主默认
    readonly: bool = False,
    roles: Sequence[str] = (),
    description: str = "",
    requires_confirm: bool = False,
    ui_hidden: bool = False,
    trigger: str = "",                    # 仅 Role 上可写
    implements: str | None = None,        # 仅 Role 上可写
    input_modes: Sequence[str] = ("text",),   # 仅自主函数可写
    output_modes: Sequence[str] = ("text",),  # 仅自主函数可写
): ...
```

装饰器只写统一元数据 `__oo_fn_meta__`；**宿主合法性在 `compile_spec` 时校验**（装饰时不知道宿主）。

**参数 × 宿主适用矩阵**（✓ 允许，✗ 编译期报错 `FN_PARAM_NOT_APPLICABLE`）：

| 参数 | Contract·确定性 | Contract·自主 | Service | Role |
| :--- | :---: | :---: | :---: | :---: |
| `autonomous` | ✓（False） | ✓（True） | ✗ 写 True 报 `FN_HOST_MISMATCH` | ✗ 写 False 报 `FN_HOST_MISMATCH` |
| `readonly` | ✓ | ✓ | ✓ | ✗ |
| `roles` / `requires_confirm` / `ui_hidden` | ✗ | ✗ | ✓ | ✗ |
| `description` | ✓ | ✓ | ✓ | ✓ |
| `trigger` / `implements` | ✗ | ✗ | ✗ | ✓ |
| `input_modes` / `output_modes` | ✗ | ✓ | ✗ | ✗ |

> [!NOTE]
> `roles` / `requires_confirm` / `ui_hidden` 目前在 `ServiceInterface.@op` 上被**静默忽略**。新语法改为报错；旧别名路径保持静默忽略（见 §4）。

### 3.3 `FnSpec`（统一编译产物）

```python
@dataclass(frozen=True)
class FnSpec:
    name: str
    owner: str                    # 契约名 / Service 名 / Role 名
    host: Literal["contract", "service", "role"]
    autonomous: bool
    readonly: bool
    description: str
    input_model: type[BaseModel]  # 一律由 Python 签名编译；空形参 = 空模型
    output_type: Any
    input_modes: tuple[str, ...] = ("text",)
    output_modes: tuple[str, ...] = ("text",)
```

`ServiceMethodSpec`（Service 实现，含 `fn` / `ctx_param_name` / `roles` 等）与 `SopSpec`（Role 实现）保留，分别新增指向 `FnSpec` 的引用，避免一次性改动 engine 与 runner 的消费代码。

### 3.4 `Role` 上的 `@fn`：自然语言实现与签名

- `Role` 上被 `@fn` 装饰的方法 = 一条 SOP，docstring 是指令，`trigger` 是触发描述。
- **形参即签名**：方法形参编译为 `input_model`，用于 A2A 卡 `inputSchema` 与公开网关校验。
- **空形参兼容规则**：形参为空时，入参由触发它的 `WorkItem` 载荷承载，行为与现在的 `@sop` 完全一致。
- **实现契约时的签名对齐**：
  - Role 实现的形参非空 → 必须与契约函数形参名集合一致，否则 `CONTRACT_SIGNATURE_MISMATCH`；
  - Role 实现的形参为空 → 允许（兼容现有全部示例：契约 skill 带形参、Role `@sop` 零形参）。

### 3.5 实现约束（宿主同质）

- `Service` 继承的契约必须**只含确定性函数**，否则 `SERVICE_CANNOT_IMPLEMENT_AUTONOMOUS_FN`。
- `Role` 继承的契约必须**只含自主函数**，否则 `ROLE_CANNOT_IMPLEMENT_DETERMINISTIC_FN`。
- 理由：A1——函数体性质由宿主决定。混合契约**只可能由外部对象实现**（例如一家外部公司同时提供报价接口与谈判代理）。

### 3.6 混合契约（分阶段放开）

- **第一阶段**：`Contract` 内所有函数的 `autonomous` 必须一致，否则 `MIXED_CONTRACT_NOT_YET_SUPPORTED`。语法与元数据已按函数级落地，只是校验收紧。
- **第二阶段**：运行态关键路径改为**按函数解析**（§3.9），再放开混合。
- 理由：第一阶段下"按名字分类"的 150 处判断仍然正确，零误路由风险。

### 3.7 注册与真源

```python
@onto.contract                      # 新：注册并 use 自身
class Supplier(Contract): ...

onto.use(Supplier, trust="counterparty", alias=None)
```

- `onto.contracts: dict[str, ContractSpec]` 为**唯一真源**。
- `onto.service_interfaces` / `onto.agent_interfaces` 降为**派生视图**：在 `use()` 时由 `ContractSpec` 同步生成 `ServiceInterfaceSpec` / `AgentInterfaceSpec`（确定性函数 → `operations`，自主函数 → `skills`）。现有约 35 个消费文件零改动。
- `extend()` 合并 `contracts` 并重建视图；冲突检测沿用 `_same_registration`（按 `cls` 判同）。
- 派生视图对外只读：第一阶段以约定 + 测试保证（全仓无外部写入点需在实施时复核），第二阶段可换成 `MappingProxyType`。

### 3.8 `trust`

- **第一阶段**：经 `@onto.contract` 注册且含自主函数的契约，`trust` 必须在类上或 `use(..., trust=...)` 边上给出，否则 `CONTRACT_TRUST_REQUIRED`；确定性契约写 `trust` 报 `FN_PARAM_NOT_APPLICABLE`。
- 旧路径不变：`onto.agent_interface` 仍要求类级 `trust`；`onto.use(AgentInterface子类)` 仍允许不写（现有示例如 `fiscal_grant.use(...)` 依赖此行为）。
- **长期方向（不在本 RFC 落地）**：所有契约统一在边上声明 `trust`，确定性外部服务默认 `counterparty`，使 `trust` 成为纯粹的"能力收窄"维度。

### 3.9 运行态路由

- **第一阶段**：保持按名字分类（因同质约束而正确）。`runtime.bind` 校验 `trust` 对齐的逻辑不变。
- **第二阶段**：新增唯一解析入口

  ```python
  onto.resolve_fn(target: str | type[Contract], fn_name: str) -> tuple[ContractSpec, FnSpec]
  ```

  并替换以下运行态关键路径的按名分类：`engine._resolve_external_contract`、`engine.bind`、`engine.enable_sandbox_isolation`（`SandboxAdapterGuard.kind` 改为按函数）、`_call_readonly`、`invoke_external`、`_tx_context.emit_service_call`、`bindings.py`（外部主体判定改为 `in onto.contracts`）、`osdk.py` L538、`gateway.py`。
- 适配器协议不变（已统一）；混合契约绑定**一个**适配器，`attach_spec` 收到 `ContractSpec`，旧适配器继续收到派生视图（兼容）。
- **第三阶段**：蓝图视图（`dsl_mermaid*.py`）与 MCP / 卡片改为消费 `contracts`，混合契约在泳道中按函数分别着色。

### 3.10 投影

| 输入 | 投影 |
| :--- | :--- |
| 确定性函数 | OpenAPI 3.1（与现 `ServiceInterfaceSpec.to_openapi` 字节级一致） |
| 自主函数 | A2A Agent Card；**新增** `inputSchema`（来自 §3.3 的 `input_model`，空模型时省略，保证旧输出不变） |
| 混合契约（第二阶段） | 同名同时产出 OpenAPI 文档与 A2A 卡，各自只含对应函数 |
| 公开 `Role` | 现有 `to_agent_card`；SOP 形参非空时附 `inputSchema` |

### 3.11 参数校验的引入节奏

- 自主函数获得 `input_model` 后，**第一阶段只编译与投影，不在 `invoke_external` / `handle_work_item` 路径上强制校验**（现有调用方可能传入与形参不完全一致的载荷）。
- 第二阶段在全量回归确认无破坏后开启强制校验。

---

## 4. 兼容与别名

| 旧名 | 新语义 | 必须保留的旧行为 |
| :--- | :--- | :--- |
| `ServiceInterface` | `Contract` 子类，`__oo_default_autonomous__=False`，`__oo_implicit_fns__=True` | 未装饰的公开方法也算操作；`roles` 等参数静默忽略 |
| `AgentInterface` | `Contract` 子类，`__oo_default_autonomous__=True`，`__oo_implicit_fns__=False` | 只有被装饰的方法才算 skill；类级 `trust` / `protocol` 继续生效 |
| `@op(...)` | `fn(...)`，宿主决定身份 | 用在 `AgentInterface` 上目前被忽略 → 别名路径继续忽略（不引入混合） |
| `@skill(...)` | `fn(autonomous=True, ...)` | 用在 `ServiceInterface` 上目前被忽略 → 别名路径继续忽略 |
| `@sop(trigger=, implements=)` | `fn(trigger=, implements=)`（仅 Role） | 零形参行为不变 |
| `@readonly` | 设置 `__oo_fn_meta__["readonly"]` | 可叠加在任一别名上 |
| `onto.service_interface` / `onto.agent_interface` | 内部转调 `onto.contract` 的同一路径 | `agent_interface` 仍强制类级 `trust` |
| `ServiceInterfaceSpec` / `AgentInterfaceSpec` / `SkillSpec` / `ServiceOperationSpec` | 由 `ContractSpec` 派生的视图类型 | engine 中的 `isinstance` 断言继续成立 |

- 联邦层 `federation/contracts.py`、`federation/registry.py` 直接读取 `__oo_op_meta__` / `__oo_skill_meta__`，改为统一读取函数 `get_fn_meta(func)`。
- **示例本体与 `openontology_stdlib` 零改动**（守 M1×M2 隔离）；迁移到新语法另交建模师按本体逐个进行。
- 旧名退役（加入 Gate 4 禁用词）另起 RFC，前提是全部 M1 本体完成迁移。

---

## 5. 不在范围

- `@action`：原子状态转移 δ，不是高阶函数，不并入。
- `@webhook`：保持为 `Service` 上的入站特化，不并入。
- `Service` 与 `Role` 本身不合并（A3：能力是参数还是闭包，这一区分保留）。
- `EventInterface`（RFC-0010）是否也统一为函数：另议。
- `trust` 的统一化（§3.8 长期方向）。

---

## 6. 实施分阶段

```mermaid
flowchart LR
    P0["第零阶段<br/>拆模块腾出行数空间<br/>零行为变化"] --> P1["第一阶段<br/>Contract + @fn + 别名<br/>同质约束 · 派生视图"]
    P1 --> P2["第二阶段<br/>按函数解析运行态路径<br/>放开混合契约 · 开启参数校验"]
    P2 --> P3["第三阶段<br/>蓝图视图 / MCP / 卡片<br/>文档与 Skills"]
```

| 阶段 | 内容 | 退出条件 |
| :--- | :--- | :--- |
| **0** | `dsl.py`（4173 / 4200 行）拆出两个纯净模块：`dsl_signature.py`（`_compile_params_model` / `_eval_annotation` 等签名编译工具）与 `dsl_contract.py`（契约与函数声明）。依赖方向 `errors → dsl_signature → dsl_contract → dsl`。同步把两个新模块加入 Gate 1 扫描目标与 Gate 2 的 `dsl` 层判定 | 全量回归与 Gate 1–6 全绿，行为零变化 |
| **1** | §3.1–§3.8、§3.10（不含混合）、§4 | 新增等价性测试全绿；全部示例零改动通过 |
| **2** | §3.6 放开、§3.9、§3.11 | 混合契约端到端测试（外部对象同时提供确定性与自主函数）通过 |
| **3** | 蓝图视图、MCP、双端卡片；`architecture.md` 概念矩阵由 2×3 改为"Entity + 主体（Service / Role）+ Contract（函数级自主标注）"；插件 Skills / 规则同步 | 无头浏览器验收、双端打包一致 |

---

## 7. 测试计划

1. **等价性（最关键的兼容证明）**：同一契约分别用旧语法与新语法声明，断言 `ServiceInterfaceSpec` / `AgentInterfaceSpec` 字段、`to_openapi()`、`to_agent_card()` 输出完全相等（自主函数 `inputSchema` 新增字段除外，单独断言）。
2. **宿主校验**：§3.2 矩阵中每个 ✗ 一条用例，断言错误码。
3. **同质约束**：第一阶段混合契约报 `MIXED_CONTRACT_NOT_YET_SUPPORTED`；`Service` 实现自主契约、`Role` 实现确定性契约分别报错。
4. **Role 签名**：零形参实现带形参契约通过；非空且不一致报 `CONTRACT_SIGNATURE_MISMATCH`；公开 Role 的 A2A 卡带 `inputSchema`。
5. **派生视图**：`onto.contracts` 与两张视图一致；`extend()` 后一致；同名不同类冲突报错。
6. **联邦**：`federation` 两个模块在新旧语法下产出相同的水平协议描述。
7. **全量回归**：`tests/` 与 `examples/*/tests` 全部用例零改动通过。
8. 测试一律使用匿名最小本体，不依赖具体行业示例（Gate 3）。

---

## 8. 风险与开放问题

| # | 风险 / 问题 | 当前处理 |
| :--- | :--- | :--- |
| R1 | 别名语义差异（未装饰方法是否算函数）漏保留，导致示例行为悄悄变化 | §4 显式列出 + §7.1 等价性测试 |
| R2 | 自主函数一旦开启参数校验，可能打破现有载荷不规整的调用 | §3.11 推迟到第二阶段，先全量回归 |
| R3 | 派生视图被外部代码写入，与真源不一致 | 实施时全仓复核写入点；第二阶段改只读映射 |
| R4 | 新模块漏进门禁扫描范围（现有 `stereotypes.py`、`objectives.py`、`primitives.py` 已不在 Gate 1 目标列表中） | 第零阶段同步补齐；现有遗漏是否一并补齐，**待定** |
| Q1 | `@fn` 名字较泛，是否与用户代码冲突 | 倾向保留（DSL 命名空间内可控），待定 |
| Q2 | 混合契约第二阶段是否真的需要，取决于外部对接的实际需求 | 第一阶段落地后按真实需求再决定是否进入第二阶段 |
| Q3 | Role 形参非空时，入参从 WorkItem 载荷还是从调用参数取，二者冲突如何裁决 | 待定；倾向"调用参数优先，载荷补缺" |

> [!IMPORTANT]
> 实施前需协调：当前工作区存在其他会话未提交的改动（`examples/person_clockin_demo/`、`tests/test_rfc0010_fractal_world_instance.py`、`tests/test_virtual_society.py`），第零阶段拆模块会与之产生合并冲突风险。
