# OpenOntology 系统集成架构原理

- **文档定位**：定义 OpenOntology 跨系统与多世界模型实例集成的第一性原理、分类边界、协议分层、实体同一性机制与规模化演进边界。
- **关联文档**：
  - [architecture.md](architecture.md)（OpenOntology v4 2×2 神经-符号核心架构）
  - [rfc_m2_pim_purity_and_scale.md](rfc_m2_pim_purity_and_scale.md)（RFC-0004：PIM 纯洁性、PSM 透明与遗留系统同步）
  - [rfc_federation_and_virtual_society.md](rfc_federation_and_virtual_society.md)（RFC-0006：跨行业协议联邦、L0 物理守恒与虚拟社会）
  - [correctness_assurance_methodology.md](correctness_assurance_methodology.md)（神经-符号正确性保证与先验密度边界）
  - [user_manual.md](user_manual.md)（最终业务用户零代码手册） · [agent_engineering_manual.md](agent_engineering_manual.md)（研发与 Agent 工程手册）

---

## 一、总纲与统一神经-符号集成公理

传统企业集成（EAI / ESB / EDI / 点对点 REST API）的根本瓶颈在于**强耦合前置成本**：任意两套系统在交换第一条业务消息之前，必须由人类工程师手工对齐表结构、主数据主键、接口 Schema 与异常状态机。这种模式在单一企业内部可行，但面对跨组织、跨行业乃至千万级自治实体的开放协作网络时，会撞上 $O(N^2)$ 接口爆炸与长尾语义无法穷举的死墙。

OpenOntology 的系统集成建立在一条**贯穿主数据与流程协作的统一神经-符号公理（Unified Neuro-Symbolic Integration Law）**之上：

> **连续/联结侧（LLM 共享常识先验、自然语言交互、语义向量相似度）只负责发现、召回、意图理解与提案起草；离散/符号侧（权威公共标识、强契约接口、REA 经济对偶与物理守恒律、法定制度红线与持久化映射表）负责语义坍缩、确权、签名与落账。**

该公理派生出两条不可逾越的工程铁律：
1. **禁止常识裸写账本**：任何自然语言协商或常识推理结果，在修改业务状态、转移资金或交割实物前，必须通过**语义坍缩闸门（Semantic Collapse Gate）**冻结为强类型、可校验的结构化承诺或凭证，并经由双方符号内核校验落盘。
2. **禁止向量盲猜合并**：任何语义向量距离或模糊文本匹配结果，只能用于**候选主数据召回**，严禁仅凭相似度阈值自动合并实体同一性。

---

## 二、两个正交维度与三层零重叠集成全景

系统集成首先按两个正交维度切分，并与**传统遗留软件适配**严格解耦，避免架构概念重影。

### 2.1 两个正交切分维度

1. **维度一：集成对象（What）**
   - **主数据集成（Entity Identity & Master Data Integration）**：解决跨系统之间的**实体同一性问题**——判定系统 A 中的记录与系统 B 中的记录是否指向现实世界中的同一个物理主体、商品或资产。
   - **应用集成（Multi-World Process & Collaboration Integration）**：解决多个自治世界模型实例之间如何交换商业承诺、协同执行业务流程、触发状态流转并完成跨边界闭环。
2. **维度二：耦合与治理范式（How）**
   - **强契约接口集成（Schema-First / Contract-Bound Integration）**：协作双方事前对数据结构、动词签名与状态机达成显式一致。在机器侧体现为 OpenAPI 3.1 与强类型结构化接口；在人类组织内部体现为**标准业务单据与审批流**（从架构本质上看，标准单据即人类组织内部的强类型 API）。
   - **制度中介式零知联邦集成（Institution-Mediated & Common-Sense Open Federation）**：协作双方对彼此内部模型、表结构与流程完全无知（自治黑盒），无需事前点对点联调，仅依托公共的 **「显式制度（Formal Institutions）+ 共享常识（Shared World Prior）」** 完成发现、理解、协商、履约与守恒对账。

### 2.2 正交 2×2 集成矩阵

| | **强契约接口集成（组织内部 / 紧耦合伙伴）** | **制度 + 常识零知联邦（开放市场 / 陌生自治主体）** |
| :--- | :--- | :--- |
| **主数据集成（同一性）** | **内部主数据治理（MDM）+ `Crosswalk` 映射表 + 人工确认消歧**；双方掌控或约定共享编码体系 | **权威公共标识与登记簿（USCC / GS1 / 账号）+ 边界接待员交互式实体接地（向量召回 + 澄清确认）+ 本地 `Crosswalk` 沉淀**；严禁跨组织同步私有主数据库 |
| **应用集成（实例协作）** | **OpenAPI 3.1 / 内部结构化单据契约**；低延迟、确定性直连、零歧义、0 Token 成本 | **常识层（A2A 自然语言交互与对外接待门面）→ 语义坍缩闸门 → 制度层（REA 经济对偶协议族 + 法定 ADICO 规章 + L0 物理守恒）** |

### 2.3 必须单独划清的独立边界：传统遗留软件集成（Brownfield Legacy Integration）

现实企业中，将 OpenOntology 世界模型接入公司现有的老 ERP、老 CRM、网银通道或第三方 SaaS，**不属于“多世界模型实例协作”**（对端是无自治能力的传统软件），而属于**单世界模型的身体接线层（PSM Peripheral Adaptation）**：
- **后台镜像同步（轨道 A）**：通过 PSM 层声明式 `SyncRule`、零孪生 `BidirectionalSyncAdapter` 与 `CrosswalkTable` 静默完成双向数据同步，对 PIM 纯业务模型与一线操作员保持 **100% 透明**（详见 [RFC-0004](rfc_m2_pim_purity_and_scale.md)）。
- **商业外部承诺（轨道 B）**：真实动钱、开票、发运等不可逆外部承诺经由 `ServiceInterface`、`ServiceOutbox`（同事务发件箱）与 `@webhook` 幂等回调完成，并在业务预演卡片中显式接受操作员双哈希确认。

---

## 三、应用集成：强契约直连与「制度 + 常识」开放联邦

```mermaid
flowchart LR
    subgraph EXT["外部来客（陌生企业世界模型 / 终端客户）"]
        CALLER["零内部先验调用方"]
    end

    subgraph COMMON["共享常识层（联结主义 · 泛化与破冰）"]
        FRONT["对外接待门面 / A2A 协商通道\n自然语言意图理解 · 非标条款磋商"]
    end

    subgraph GATE["语义坍缩闸门（Semantic Collapse Gate）"]
        COLLAPSE["结构化承诺与凭证冻结\n排异核对 · 提示词注入隔离 · 权限与红线校验"]
    end

    subgraph INST["显式制度层（符号主义 · 守恒与确权）"]
        REA["REA 经济对偶协议族\n承诺 · 实物交割 · 资金清算 · 劳务 · 财税"]
        GEN["非价值交换标准协议\n主体资质核验 · 行业自定义协同"]
        L0["L0 物理守恒与 ADICO 法定规章\n资金守恒 · 保管权唯一 · 承诺双边闭环"]
    end

    subgraph LOCAL["本端世界模型（强契约内部域）"]
        CORE["内部强类型 API / 单据状态机\n本地 ACID 账本 · 绝对数据主权"]
    end

    CALLER -->|"自然语言 / A2A"| FRONT
    FRONT -->|"起草提案与澄清"| COLLAPSE
    CALLER -->|"已固化高频直连（0 Token）"| REA
    COLLAPSE -->|"坍缩为确定性凭证"| REA
    COLLAPSE -->|"非交易协作"| GEN
    REA --- L0
    REA --> CORE
    GEN --> CORE
```

### 3.1 为什么「制度 + 常识」缺一不可

1. **只有制度、没有常识（传统 EDI / 强 API 时代）**：只能覆盖高度标准化、提前写死字段的极窄场景；面对口语化诉求、长尾选品、非标违约处置或两个从未联调过的世界模型，系统寸步难行。
2. **只有常识、没有制度（纯 LLM 对话 Agent 陷阱）**：
   - **语义漂移**：自然语言对“月底结账”“验收合格”“含税价”天然存在多义性，无法作为财务与法律真值；
   - **低先验盲区**：高先验日常场景（消费、常见采销）大模型常识可靠，但特种行业规范、企业私有返利口径不在通用常识分布内，纯靠推理必然出错；
   - **跨组织提示词注入（Prompt Injection）**：恶意对手方可在自然语言协商中诱导 Agent 绕过担保、擅改价格或泄漏内部底价。
3. **语义坍缩闸门的工程职责**：
   - **常识层只允许读取脱敏公开视野与起草提案（Draft / Proposal）**；
   - **落地前强制坍缩**：所有不可逆的商业承诺、资金划拨与货权变更，必须坍缩为强类型结构化单据/REA 承诺，经过本端符号引擎的 `@invariant`、RBAC、金额审批线与外部守恒约束硬校验后，方可写入不可篡改账本。

### 3.2 消除架构重叠：标准协议包与 REA 的统一收编

过往设计中容易出现“按标准协议包集成”与“基于 REA 集成”两套概念并列重叠的问题。本原理明确将跨世界模型协议栈**统一收编到同一套 `ProtocolPack` 机制下，按交换语义正交划分为两族**：

1. **REA 经济价值交换标准协议族（REA Protocol Suite）**
   - 底层语义唯一锚定 **REA 经济对偶元模型**（`Resource` 经济资源、`Event` 增减事件、`Agent` 经济主体、`Commitment` 双边承诺与 `Duality` 对价对偶），并受三条零行业先验的 **L0 物理守恒律**（资金守恒、实物保管权唯一守恒、双边承诺闭环）刚性约束；
   - 高频成熟资源域被预编译为强类型、带 SemVer 演化门禁的标准协议包，保留 OpenAPI 3.1 静态契约安全，杜绝退化为弱类型字典：
     - `proto-exchange`：双边商业承诺生命周期（询报价、授标、变更、取消与履约通知）及 A2A 异常协商；
     - `proto-custody`：实物资源占有权转移、交割证明与在途货损定责；
     - `proto-clearing`：资金资源双录清算、担保锁资、凭交割证明放款与退款；
     - `proto-labor`：劳动力资源交付确认与薪酬对偶核算；
     - `proto-fiscal`：无直接商业对价的法定单边转移支付（税款解缴与公共财政拨付）；
   - 未固化的长尾/非标价值交换，则通过**结构化 REA/A2A 协商通道**由双方 Agent 自由磋商条款，谈妥后坍缩为标准 REA 承诺与对偶事件入账。
2. **非价值交换类标准协议族（General Collaborative Protocols）**
   - 用于不涉及钱货对偶的跨组织协作，不强套 REA 守恒模型，但复用同一套零信任传输与 OpenAPI/A2A 契约验真底座：
     - `proto-attestation`：法定主体身份、证照资质与合规状态只读核验；
     - 领域自定义协同协议（如检验报告传输、工程变更会签、跨机构工单派发）。

### 3.3 区分「即期单次接待」与「跨期持久双边对账」

无论进入边界的是真人消费者还是另一家企业的采购 Agent，在本世界模型看来都是**对内部无知的外部主体**，统一经由对外接待门面（`Public Role` / Counterparty 边界）接入。但两者在状态生命周期上有清晰分界：
- **即期单次服务（如 C 端零售、餐饮食宿）**：接待员靠常识理解需求、完成实体接地后调用店内强契约单据，钱货当场两清，外部调用方无需维护跨期双边账本；
- **跨期双边联邦协作（B2B 供应链、工程分包、多边清算）**：常识协商后必须在双方世界模型中建立持久化双边承诺状态机，持续追踪分批交割、票据、货损争议与尾款核销，并接受 L0 物理守恒审计。

### 3.4 传输协议与耦合范式的清晰解耦

严禁把 **OpenAPI / A2A** 简单混同于“强契约 vs 自然语言”：
- **OpenAPI 3.1 + `@webhook`** 主要承载确定性、强类型请求/回调（用于公司内部强契约集成及开放社会中已固化的 REA/标准协议包）；
- **A2A（Agent-to-Agent / `WorkItem` 任务信封）** 主要承载异步任务流与开放式自然语言协商（用于开放社会中的常识沟通、实体对齐澄清、非标条款磋商与异常争议调解）。

---

## 四、主数据同一性集成：威权锚点 × 边界交互接地 × `Crosswalk` 沉淀

跨世界模型协作的核心前提是**各自保持数据主权独立**——任何组织不得直接读写对端底层数据库，也不得将内部自增 ID 或数据库 UUID 当作跨组织通用主键。

### 4.1 为什么严禁单独使用语义向量距离自动合并主数据

嵌入向量距离（归一化后的 L2 欧氏距离与余弦距离单调等价：$\|u - v\|_2^2 = 2(1 - \cos(u, v))$）适合表达“语义相似”，但**语义高度相近绝不等价于物理世界中的同一个实体**：
- **法人主体误并风险**：`"华为技术有限公司"` 与 `"华为终端有限公司"` 向量距离极近，实为两个独立纳税与签约法人，误并将引发合同主体错误与税务违章；
- **工业与医药规格误并风险**：`"304不锈钢六角螺栓 M8×20"` 与 `"M8×25"`、`"阿莫西林胶囊 0.25g"` 与 `"0.5g"` 语义几乎重合，自动合并将直接导致库存错乱、生产 BOM 报废甚至用药安全事故；
- **同物异名漏召回**：企业内部俗称与国标全称、改名前后企业名在向量空间中距离可能较远。

因此，语义向量在 OpenOntology 中**被严格降级为“候选召回器（Candidate Retriever）”**，绝不拥有实体合并的自动裁决权。

### 4.2 三层实体同一性解析架构

1. **第一层 · 权威公共标识精确匹配（Deterministic Authority Match）**
   - 存在法定或行业权威编码（如统一社会信用代码 USCC、GS1 商品条码 GTIN、海关 HS 编码、银行结算账号）时，经 `ExternalIdentifier(scheme, code)` 与 `proto-attestation` 核验后**直接确定性认定同一**（0 轮协商、零歧义）。
2. **第二层 · 边界交互式实体接地（Boundary Interactive Entity Grounding）**
   - 缺失权威公共编码、且双方首次陌生接触时，由持有本端主数据目录只读视野（脱敏、零成本底价泄漏）的**前台接待岗 / 边界 Agent**负责将模糊自然语言安全坍缩为本端唯一主键：
     - 用归一化语义向量 + 关键词检索在本地主数据中召回 Top-K 候选；
     - 若命中唯一且关键排异属性（规格、型号、计量单位、主体名称）一致，进入双向确认；
     - 若存在多候选或关键属性缺失，**严禁按距离最近盲猜下单**，必须通过交互式澄清追问由发起方确认，完成精确接地。
3. **第三层 · 本地 PSM `Crosswalk` 映射沉淀（Persistent Bilateral Caching）**
   - 一旦两个长期协作的世界模型首次完成双向实体对齐确认，双方各自在本地 **PSM `CrosswalkTable`** 中静默写入 `(peer_org, bilateral_ref) ↔ local_pk`（对 PIM 纯业务层完全透明）；
   - 自第二次交易起，直接命中 `Crosswalk` 走第一层确定性直通，**消除重复沟通的 Token 成本与二次歧义**。

### 4.3 双边主数据对齐协作子协议（Bilateral Entity Alignment Sub-Protocol）

为防止两个 Agent 自由聊天时出现“半边坍缩、礼貌幻觉错配（如一侧按箱、一侧按瓶）或无限拉扯死循环”，本架构定义一个**极薄、行业无关、按需惰性触发（Lazy On-Demand）**的对齐子协议，直接运行在 A2A 异步任务信封上：

```mermaid
sequenceDiagram
    participant A as "发起方世界模型 A"
    participant B as "接收方接待边界 B"
    A->>B: "PROPOSE（可选公共编码 + 自然语言描述 + 脱敏特征摘要）"
    alt "命中权威编码 / 已有 Crosswalk（0 轮跳过）"
        B-->>A: "直接进入主交易协议"
    else "本地向量召回存在多候选或缺失关键区分项（最多 N 轮，如 N=4）"
        loop "有界澄清循环（round <= max_rounds）"
            B-->>A: "CLARIFY（澄清问题 + 脱敏候选排异属性列表）"
            A->>B: "PROPOSE / 补充答复（回查自身主数据或人工确认）"
        end
    end
    alt "双边唯一命中且核对无误"
        B-->>A: "CONFIRM（回传脱敏确定性规格摘要 + 双边商业锚点）"
        A->>B: "CONFIRM（双向 Echo-Check 确认口径一致）"
        Note over A,B: "各自锁定本地 PK，并静默写入本地 PSM Crosswalk"
    else "无匹配 / 单位不兼容 / 超出轮次上限"
        B-->>A: "UNRESOLVED（NO_MATCH / UNIT_MISMATCH / AMBIGUOUS_LIMIT_EXCEEDED）"
        Note over A,B: "硬熔断退出，转人工处理或新品建档，绝不盲猜凑合"
    end
```

- **三档自适应轮次**：`0 轮`（权威码或 Crosswalk 命中直通）→ `1 轮`（描述充分无歧义快路径）→ `2~4 轮`（有界消歧，超上限硬熔断）；
- **双向 Echo-Check 确认**：接收方必须回传**不含成本/隐私的确定性摘要**（品名、规格、计量单位、外部商业锚点），发起方核对与自身主数据或意图一致后回发 `CONFIRM`，方可视为双边坍缩完成；
- **惰性触发原则**：不强制作为所有交易的独立前置仪式；仅当来单解析遇到未知自然语言指称或未登记标识时按需拉起，确认后立即无缝续接主交易流。

### 4.4 跨组织数据主权红线

1. **零跨组织共享数据库**：每个世界模型独享本地事务存储，绝不跨企业开放直连 SQL 或共享表。
2. **零内部主键暴露**：内部自增 ID、内部 UUID 与老系统影子单号严禁越过组织边界，对外仅传递公共权威标识或双边商业凭证号（`ExternalIdentifier`）。
3. **零跨组织分布式事务锁（2PC）**：跨企业一致性统一通过**幂等键 + 事务内发件箱 + 异步状态机 + REA 逆向冲正/赔偿事件**实现最终一致与物理守恒。
4. **敏感字段物理不出境**：标记为 `masked=True` 的内部成本底价、个人联系方式、隐私档案绝不允许进入对外接待目录、对齐澄清消息或联邦载荷。

---

## 五、最小虚拟社会与法域分层架构

开放社会联邦需要一套逻辑上的**公共制度基座（Logical Institutional Substrate）**来提供主体背书、资金清算与合规约束。本架构严格执行 **「抽象最小制度内核 × 可插拔法域默认包」** 的两层分离，**严禁将特定国家制度或企业私有主数据硬编码焊死在平台底座中**。

### 5.1 最小公共制度内核（法域无关 · 3 个不可再拆的公共角色）

1. **主体登记与信用背书节点（Registry & Attestation Authority）**：签发与核验法定主体唯一编码、存续/吊销/异常状态（对应 `proto-attestation`）；
2. **双录清算与担保托管节点（Clearing & Escrow Authority）**：管理结算账户、原子转账、交割解锁担保托管，守住全网资金守恒（对应 `proto-clearing`）；
3. **公共财税与法定规章节点（Fiscal & Regulatory Authority）**：承载声明式制度条款（ADICO 税率、反垄断、合规稽查）、税款解缴与公共转移支付（对应 `proto-fiscal`）；
*(注：实体商品流通网络按需挂载第 4 个公共角色——第三方物流交割存证 `Custody`，对应 `proto-custody`。)*

### 5.2 公共登记簿 vs 企业主数据主权边界

| 归属 | 数据范围 | 治理原则 |
| :--- | :--- | :--- |
| **最小虚拟社会（公共制度层）** | 法定主体名录（信用代码、企业全称、存续状态）、公共清算账户名录、只读公共标准码表（税收分类码、HS 编码、国标计量单位） | 仅维护全社会通用的“身份与度量衡”，绝不触碰企业内部业务 |
| **各企业世界模型（私有主权层）** | 企业私有商品 SKU、非标物料 BOM、内部客户分级、合同协议价/底价、供应商评价与库存明细 | 绝对归属本企业数据主权，跨企业仅经权威码、接待员接地与本地 `Crosswalk` 映射 |

### 5.3 官方中国默认预置包（L2 `cn_minimal_society`）与生产无缝切真

为兼顾国内企业“开箱即用”与“架构可演进/可出海/可生产切换”双重诉求：
- **开发与仿真验收期**：一键加载官方 L2 预置包 **`cn_minimal_society`**，内置中国工商（18 位 USCC 统一社会信用代码与存续核验）、中国税务（增值税率、价税分离、数电票与 10 年电子会计档案红线、税收分类码）与中国银行清算（CNY 对公账户与担保托管），零配置拉起全社会实盘推演；
- **真实生产上线期**：因为企业纯业务大脑（PIM）只依赖法域无关的抽象标准协议，**上线时 PIM 无需改动一行代码**，仅在企业自身的接线层（PSM `runtime/`）将适配器目标从虚拟社会节点切换为真实工商查询 API、国家数电票通道与真实商业银行网银接口即可平滑切真；
- **跨国与跨境扩展**：面向其他法域（如欧盟增值税、美元清算）仅需挂载对应 L2 法域覆层包，平台 M2 内核保持零污染。

---

## 六、千万级世界模型零知协作的规模化边界与演进路线

要将开放世界模型联邦从“几家企业沙盘联调”扩展至 **千万级（$10^7$）自治世界模型零知协作**，必须同时满足三项数学前提、补齐四块规模化拼图，并严守范围边界。

### 6.1 规模化的三项核心数学前提（本架构已具备）

1. **$O(1)$ 接入复杂度**：单节点仅需适配极薄的公共制度协议与开放接待规范，彻底消灭 $O(N^2)$ 点对点对接墙；
2. **零全局锁水平扩展**：本地 ACID + 跨边界异步幂等消息 + REA 守恒补偿，无全局分布式事务锁竞争；
3. **成本结构收敛（1% 常识冷启动 + 99% 零 Token 直连）**：LLM 算力仅消耗在 1% 的首次陌生破冰、交互式实体接地与异常争议协商；一旦对齐固化进 `Crosswalk` 与标准协议包，99% 的复购与高频交易以 0 Token、毫秒级确定性直连运行。

### 6.2 迈向千万级规模必须预留的四块分布式与制度拼图

在真实生产社会达到万级以上节点之前，必须逐步补齐以下四层基础设施（离线仿真可简化托管，生产大规模网络不可或缺）：

1. **分层服务发现与能力路由层（Discovery & Routing Directory）**
   - 解决“在千万个世界模型中找谁交易”的问题：类似 DNS + 行业目录/撮合市场，按品类、区域、资质与信用将千万节点先收敛至极少数候选，再由 Agent 上门敲击对应接待门面，避免全网广播扫描。
2. **可验证履约信誉与托管争议仲裁出口（Verifiable Reputation & Arbitration Protocol）**
   - 开放网络必然存在空壳女巫攻击、恶搞提示词注入与履约赖账；仅靠担保锁资无法打破“货损责任各执一词”的托管僵局；
   - 必须建立基于历史签认 REA 履约/违约凭证的**可验证信誉分**，并在担保托管合约中绑定第三方**争议仲裁协议**（凭仲裁机构签章裁决书强制触发托管划扣或原路退款）。
3. **制度节点的离线密码学验真与分级分片（PKI / Verifiable Credentials & Tiered Clearing）**
   - 工商、银行、税务三大制度角色仅是**逻辑协议统一**，物理上绝不能做成三台全局中心服务器；
   - 主体资质核验应向**非对称公钥签名 / 可验证凭证（VC）离线验真**演进，避免每笔交易高频回源查询中心工商库；资金清算应遵循现实金融体系的**多清算行分级记账 + 净额轧差（Tiered Clearing & Netting）**模型。
4. **反厚腰化纪律（Anti-Thick-Waist Invariant）**
   - 公共制度基座必须永久克制，只统一“度量衡、基础法权、身份与清算接口”；绝不允许公共层把手伸进企业内部的数据模型、审批流或私有主数据，避免因中心信息过载与官僚摩擦导致生态僵化。

### 6.3 协议结晶演化规律与显式非目标（Explicit Non-Goals）

- **历史演化规律**：人类社会与商业网络天然存在 **「制度 + 常识协商 → 高频稳定模式固化 → 强契约标准单据 / API」** 的演进规律（例如口头商事习惯逐步沉淀为提单、信用证、SWIFT 与 OpenAPI）。
- **现阶段显式非目标（Non-Goals）**：本阶段**不构建**从对话日志自动合成并全网推广新标准协议的“自动协议演化引擎”；新标准协议包继续通过人工/架构师审定 + 虚拟社会机制设计压力测试 + SemVer 破坏性变更门禁受控发布。

---

## 七、OpenOntology v4 现状诚实对照矩阵（已落地 vs 待补齐）

下表客观对照当前代码库真实状态，作为后续底座研发、测试与用户手册更新的准确基线（绝不将规划项包装为已实现能力）：

| 能力模块 | 当前状态 | 代码位置 / 证据 | 后续工程补齐方向 |
| :--- | :--- | :--- | :--- |
| **传统遗留系统 PSM 透明集成**（`SyncRule` + 零孪生同步 + `Crosswalk` + `ServiceOutbox` + 波普尔对账） | **已完整落地** | [sync_rules.py](../openontology/runtime/sync_rules.py)、[adapters.py](../openontology/runtime/adapters.py)、[falsifier.py](../openontology/runtime/falsifier.py) | 持续通过双端黑盒验收维持零退化 |
| **强契约 OpenAPI 3.1 / A2A Card 投影与对外接待岗（`public=True`）** | **已完整落地** | [dsl.py](../openontology/dsl.py)、[serve.py](../openontology/serve.py)、[_m0_worker.py](../openontology/mcp/_m0_worker.py) | 已附带 `Gate_Public_Ref_Reachability_Advisory` 保障目录可达 |
| **6 套标准水平协议包 + 协议族收编 + 第 7 套对齐子协议 + 进程内/HTTP 零信任联邦 + SemVer 门禁** | **已完整落地** | [protocols.py](../openontology/protocols.py)、[contracts.py](../openontology/federation/contracts.py)、[standard_packs.py](../openontology/federation/standard_packs.py)、[bus.py](../openontology/federation/bus.py)、[http_transport.py](../openontology/federation/http_transport.py)、[registry.py](../openontology/federation/registry.py) | 5 套交易/交割/清算/劳务/财税包已标注 `family="rea_exchange"`，`proto-attestation` 与 `proto-entity-alignment` 标注 `family="general"` |
| **L0 三条物理守恒律 + ADICO 制度宪章 + 虚拟社会引擎 + L2 中国最小社会默认包 `cn_minimal_society`** | **已完整落地** | [physics.py](../openontology/federation/physics.py)、[charter.py](../openontology/federation/charter.py)、[society.py](../openontology/federation/society.py)、[society_v2.py](../openontology_stdlib/society_v2.py)、[cn_minimal_society.py](../openontology_stdlib/cn_minimal_society.py) | 已含 GB 32100 18 位 USCC 核验、CNY 担保清算与越权扣划拦截、中国增值税与 10 年电子归档规则及只读国标码表，支持零 PIM 改动生产切真 |
| **强类型 REA/A2A 零信任协商与语义坍缩闸门（`collapse_rea_proposal` + `CounterpartyAdapter`）** | **已完整落地** | [protocols.py](../openontology/protocols.py)、[adapters.py](../openontology/runtime/adapters.py#L1161-L1350) | 强制校验双边对偶数量、阻断内部主键/私密字段泄露与中英文提示词注入，并向下兼容旧版字典调用 |
| **边界交互式实体接地与 4 原语双边主数据对齐子协议（向量召回 + 硬排异护栏 + 双向 Echo-Check 写 `Crosswalk`）** | **已完整落地** | [entity_alignment.py](../openontology/federation/entity_alignment.py)、[test_integration_principles_impl.py](../tests/test_integration_principles_impl.py) | 默认内置零依赖 L2 归一化字符 n-gram 嵌入器并支持热插拔外部向量模型；严禁跨法人/规格/剂量误并，确认后按对端隔离写入本地 SQLite `Crosswalk` |
| **千万级规模化拼图（分层发现目录、可验证信誉、托管仲裁协议、PKI/VC 离线验真）** | **架构预留（Roadmap）** | 尚无生产级实现 | 随多节点真实生产联邦推进按阶段演进，暂不阻塞单企业与小规模多企业落地 |
