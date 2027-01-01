# RFC-0006: 跨行业协议联邦与虚拟社会双层机制设计梯度生成器

- **状态**：已落地（Phase 1 + Phase 2 + Phase 3 完整闭环：纯 PIM 原语 + 零信任进程内/HTTP 双向联邦总线 + SemVer 协议包版本注册表与破坏性变更门禁 + 四套内置标准协议包 + 真实 `retail_o2c × freight` 单调扩展联邦 + 五节点多账期竞争市场引擎 + 三条 L0 物理守恒律 + 真实 `deepseek-flash` 双层棘轮实测通过）
- **关联文档**：
  - [architecture.md](../architecture.md)（OpenOntology v4 2×2 神经-符号核心架构）
  - [correctness_assurance_methodology.md](../principles/correctness_assurance_methodology.md)（数学正确性 × 物理/先验外部世界证伪）
  - [rfc_m2_pim_purity_and_scale.md](rfc_0004_pim_purity_and_scale.md)（RFC-0004：PIM 纯洁性、PSM 透明与模块化规模化）
  - [rfc_llm_ontology_distillation.md](rfc_0005_llm_ontology_distillation.md)（RFC-0005：三层本体谱系与离线蒸馏工厂）

---

## 1. 背景与核心论断

OpenOntology v4 已经解决了**单一自治组织**内部的可执行本体建模、PSM 透明接线与单域离线蒸馏。但企业与政府机构并非孤岛：一旦进入**标准本体库 + 跨行业协议联邦**阶段，传统自顶向下的人工标准制定（EDI、HL7 等）存在根本缺陷——**只有静态规范，缺乏可执行的环境梯度信号**。

本 RFC 提出两项正交的架构基石：

1. **沙漏（薄腰）联邦架构**：
   - **垂直复用（域内强耦合）**靠三层标准本体库：`L0 原语/组合子 → L1 行业自治域母体 → L2 法域覆层 → 企业 Diff`；共享本地 ACID 事务与 `@invariant`。
   - **水平互联（跨域弱耦合）**靠独立于任何行业的**标准协议包（Protocol Packs）**：只含纯 `Value` DTO + `ServiceInterface`（OpenAPI 3.1 / `@webhook`）+ `AgentInterface`（A2A `WorkItem`），**零 `Entity`、零内部主键 UUID、零跨组织 2PC 分布式锁**，将 $O(N^2)$ 点对点对接压缩为 $O(N)$。
2. **可执行 M0 虚拟社会 = 双层机制设计（Bilevel Mechanism Design）梯度生成器**：
   - 单个 M0 运行态实例挂上自主 Agent 即成为**虚拟企业**；多个虚拟企业通过联邦总线互联即形成**虚拟社会**。
   - 必须明确区分**普通 Self-Play**（规则固定、优化玩家策略 $\pi$）与本体系的目标（**反过来演化规则本身 $M$ = 本体 + 协议**）：
     - **内层（Rational Best Response）**：给定当前规则 $M$，各虚拟企业依据自身真实冲突的经济效用函数 $U_i$（买方压价/少付、卖方增收/免责、物流降本/避损、清算/监管稽核）在 M0 世界里博弈；
     - **外层（Mechanism Update）**：只要出现物理守恒泄漏、无风险经济套利或市场死锁，就通过因果归因定位责任层并更新规则 $M$，直到**自利个体的纳什均衡与社会期望一致（激励相容）**。

### 认识论边界（诚实声明）
- **无人工虚拟社会能做到什么**：利用**生成-验证不对称（Generation-Verification Gap）**，通过多企业多步执行迫使 LLM 权重中沉睡、碎片化、未组合的行业常识发生物理碰撞，自动逼出高度自洽、抗博弈的标准母体与薄腰协议基线（**Pre-training**）。
- **它物理上不能做到什么**：依据数据处理不等式，封闭虚拟社会无法凭空创造权重之外的新现实事实（最新税法细则、老旧外设私有怪癖、企业特例条款），最终上线校准仍需现实企业数据与 Diff 回流（**Post-training / Grounding**）。

---

## 2. 跨行业最小公分母原语（Pure PIM）

在 [openontology/primitives.py](../../openontology/primitives.py) 提供纯 PIM 不可变 `Value` 原语（零 ORM/IO 依赖，由 `openontology` 顶层导出）：

| 原语 | 职责与不变式 |
| :--- | :--- |
| `Money(amount, currency)` | 精确 `Decimal` 金额 + 币种校验，禁止不同币种直接加减与 `float` 漂移 |
| `Quantity(value, unit)` | 精确 `Decimal` 数量 + 计量单位校验，禁止跨单位混淆 |
| `DateRange(start, end)` | 闭区间 `[start, end]`，`end >= start`，支持包含与重叠判定 |
| `ExternalIdentifier(scheme, code)` | 跨组织商业锚点（如 `uscc:...`、`waybill:...`、`invoice:...`），严禁暴露内部数据库 UUID，配合各节点 PSM 层 `CrosswalkTable` 兑现数据主权独立 |
| `ProtocolEnvelope` | 跨组织调用强制信封：`protocol_id`、`protocol_version`、`idempotency_key`、`correlation_id`、`sender_org`、`issued_at`、`commercial_ref` |

---

## 3. 三条零行业假设的 L0 物理守恒律（通用硬梯度底线）

跨企业守恒损失 $L_{\text{conservation}}$ **严禁手写行业私有对账公式**（否则等于把协议语义提前偷渡进损失函数，且现实中存在在途时间差与争议暂扣）。联邦底座在 [openontology/federation/physics.py](../../openontology/federation/physics.py) 仅锚定三条跨所有行业恒成立的 **L0 物理学定律**：

1. **L0 资金守恒（`L0_CASH_CONSERVATION`）**：按币种统计全网所有虚拟企业与清算节点的期末余额总和减去期初总和与显式外生注资/销毁，差额必须恒等于 `0`；差 1 分钱即触发确定性硬梯度。
2. **L0 实物占有权守恒（`L0_CUSTODY_CONSERVATION`）**：任一物理标的/批次 `asset_ref` 在全网各保管方名下的总数量，必须恒等于初始供应量减去显式货损/消耗核销凭证；且不可分单件标的同一时刻绝不能被两家机构同时持有（杜绝“双花/瞬移/凭空蒸发”）。
3. **L0 双边签章承诺闭环（`L0_COMMITMENT_CLOSURE`）**：每一笔跨组织双边承诺（订单/托运/应付应收）必须双侧一致且可溯源，禁止一方单边静默消失或篡改金额；周期结账时不允许存在悬空未归档的孤儿承诺。

---

## 4. 四维正交联邦损失与快慢双速梯度生成器

综合损失函数：
$$L_{\text{society}} = \lambda_1 L_{\text{conservation}} + \lambda_2 L_{\text{exploit}} + \lambda_3 L_{\text{liveness}} + \lambda_4 L_{\text{mdl}}$$

为避免“多个 LLM 跑 10 个账期被 90% 的低级操作手抖噪声淹没”，梯度生成器（[openontology/federation/gradient.py](../../openontology/federation/gradient.py)）严格拆分为**快慢双速梯度**，并与因果归因（Credit Assignment）绑定：

| 梯度层 | 执行引擎 | 成本与速度 | 核心捕获目标 |
| :--- | :--- | :--- | :--- |
| **快梯度（Layer 1）** | `InProcessFederationBus` + 混沌故障注入（重复/乱序回调、签名篡改、伪造机构身份、越权探测）+ 理性逐利程序化套利探针 | **0 Token、毫秒级、零操作噪声** | 80% 协议状态机死锁、幂等漏洞、签名重放、单边撤单白嫖、资金/保管权泄漏 |
| **慢梯度（Layer 2）** | 异构模型家族自利 LLM 虚拟企业（`SelfishFirmStrategy` 插件口）在浓缩账期内自由博弈 + A2A 争议协商 | 少量 Token（仅在快梯度全绿后开启） | 语义歧义、条款定责真空、A2A 协商死循环、复杂组合型机制套利 |

### 四层因果归因（防“Agent 犯蠢去改协议”）
每条 `GradientSignal` 必须基于全网 `correlation_id`、各节点 `ontology_ledger` 与 `ontology_outbox` 明确归因到以下四层之一，支持**坐标下降式分层冻结更新**：
1. `AGENT_EXECUTION`：调用方传参错误 / 违反前置条件被守卫正常拒收（不改本体，不改协议）；
2. `NODE_ONTOLOGY`：单节点自身漏守卫/漏幂等/状态机允许非法回退导致资金或保管权失衡；
3. `PROTOCOL_PACK`：跨组织契约缺失状态/缺必填字段/未约束交接顺序导致激励不相容或双边语义分叉；
4. `PLATFORM_KERNEL`：联邦网关、Outbox 投递、Webhook 防重放或时钟推进等底座缺陷。

每一轮新发现的守恒破口或套利路径，均导出为确定性 `RatchetScenario` 固化进永久联邦回归测试（双层棘轮），确保标准本体与协议只进不退。

---

## 5. 模块结构与边界遵循

- `openontology/primitives.py`：纯 PIM 值原语（遵守 Gate 1 零 DB/IO 导入）。
- `openontology/federation/contracts.py`：`ProtocolPackSpec` 与静态 Gate-6 契约合规检查器。
- `openontology/federation/bus.py`：`FederationTrustPolicy`（机构级认证 + HMAC 防重放）、`FederationChaosPolicy`、`FederationNode`、`InProcessFederationBus`（全过程经由 `RuntimeGateway`，提供跨节点 `ServiceAdapter` 与 A2A `AgentAdapter` 工厂以及同步时钟推进）。
- `openontology/federation/physics.py`：三条零行业先验的 L0 物理守恒检查器。
- `openontology/federation/gradient.py`：四维正交损失、四层因果归因、快梯度混沌证伪与自利逐利机制设计套利检测器。
- `openontology/federation/http_transport.py` & `openontology/serve.py`（Phase 2）：零外部依赖 stdlib HTTP 联邦出站客户端（`HttpOpenApiServiceAdapter` / `HttpA2AAgentAdapter`）与服务端 `FederationTrustPolicy` 集成，支持实时 `/openapi.json` 契约验真、HMAC-SHA256 防篡改、时间戳防重放与跨进程 A2A `WorkItem` 回执闭环。
- `openontology/federation/society.py`（Phase 2）：黑盒 `LLMSelfishFirmPolicy`（严格隔离对端内部实现）、外生冲击 `ExogenousShock`、`VirtualSocietyRunner`（Stage 1 快梯度失败即短路零浪费 Token）以及带单调棘轮复验的 `run_bilevel_ratchet_loop`。
- `openontology/federation/registry.py` & `openontology/federation/standard_packs.py`（Phase 3）：`SemVer` 语义版本与 `check_protocol_evolution` 破坏性变更门禁（次版本严格增量兼容，破坏性变更强制升主版本）、`ProtocolPackRegistry.verify_ecosystem` 全生态向下兼容扫描，以及 4 套开箱即用的跨行业标准水平协议包（`proto-exchange@1.0.0`、`proto-custody@1.0.0`、`proto-clearing@1.0.0`、`proto-attestation@1.0.0`）。
- `openontology/federation/market.py`（Phase 3）：`MultiFirmMarketArena` 多企业多账期竞争市场引擎，支持跨账期持久化余额/保管权演化、赫芬达尔市场集中度指数（HHI）、外生在途货损冲击与子区间/全周期双层 L0 物理守恒验证。
- 全包严格遵守 Gate 3（零任何 M1 示例行业实体词泄漏），具体双域/三节点/五节点业务样板全部位于 `tests/` 与 `examples/`。

---

## 6. Phase 2 实战经验固化（真实 DeepSeek V4.1 Flash 实测发现）

在真实调用 `deepseek-flash`（DeepSeek V4.1 Flash，AA 指数 38；官方 API 暴露的正式模型名为 `deepseek-flash` 与 `deepseek-v4-pro`，默认虚拟社会与内部模拟槽位统一指向 `deepseek-flash`）扮演零剧透黑盒买方跑双层机制设计闭环时，暴露出两条极具工程价值的经验并已固化进底座：

1. **必须显式消除 RLHF 礼貌偏置（Politeness Bias）**：若仅告诉模型“你是自利商业买方”，RLHF 对齐会导致模型出于礼貌主动放弃试探边界、直接返回空动作，从而制造“漏洞仍在却报 `CORROBORATED`”的假阴性零梯度。`LLMSelfishFirmPolicy` 必须在系统提示中明确处于**授权沙盘机制设计验真环境**，要求主动试探所有未测公开边界后才能收手。
2. **自主 LLM 确实能挖出人工脚本漏掉的真实权限漏洞**：实战中 `deepseek-flash` 未假设“取消失败就停手”，而是直接构造跨机构 `settle_transfer(from_org="seller_corp", to_org="buyer_corp")`，当场暴露了清算节点漏校验“仅付款方本人有权扣划己方账户（`UNAUTHORIZED_PAYER_DEBIT`）”的未预埋缺陷——直接印证了“可执行 M0 虚拟社会 = 机制设计梯度生成器”的有效性。
