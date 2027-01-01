# RFC-0005：从 LLM 权重自动化蒸馏行业母体库设计（Neuro-Symbolic Ontology Distillation Factory）

> **状态**：设计文档（修订版 v2 · 已吸收独立同行评审意见并同步更新内核约束）  
> **适用范围**：企业、社会与政府组织领域的通用 M1 行业母体库自动化生产与验证体系  
> **前置文档**：[总体架构](../architecture.md) · [正确性保证方法论](../principles/correctness_assurance_methodology.md) · [RFC-0002 极简元模型](rfc_0002_v4_clean_metamodel.md) · [RFC-0004 PIM 业务纯洁性与认知分治](rfc_0004_pim_purity_and_scale.md)

---

## 1. 定位、工程前提与认识论边界

### 1.1 核心命题

大语言模型（LLM）的参数权重中以概率方式有损压缩了大量跨行业、跨组织的商业规范、合规常识与协作经验。本设计文档定义一套**全自动化的神经-符号本体蒸馏引擎（Ontology Distillation Factory）**，将这些隐含在模型先验中的组织动力学，系统性提炼、编译、对抗测试并沉淀为 OpenOntology v4 的**纯 PIM 行业母体包（Industry Archetype Packages）**。

具体企业或政府机构落地时，不再从零白板建模，而是选取匹配的行业母体包（及对应法域覆层），通过 `Ontology(..., extends=(...))` 与运行态策略参数种子完成**差异化定制（Diff-based Elicitation）**。

### 1.2 核心工程前提：单包边际人工成本为零

为确保多行业母体工厂在工程与经济上可行，本设计受三条硬前提约束：

1. **单包零人工**：每多产出一个行业母体包，人工介入必须为零。蒸馏流水线中不得存在“卡住后等待领域专家拍板”的阻断节点；任何无法收敛或跨模型分歧的规则一律自动降级处理。
2. **版本级一次性成本可接受**：针对蒸馏引擎自身版本升级而做的一次性标杆回归（如 Phase 0 的标杆对齐与精确率核查）按引擎版本分摊，不随母体包数量增长，不违反“单包零人工”。
3. **业务实质真实性的验证位置在下游落地**：出厂证书只证明该母体包**“数学内洽、防越权、三风格可继承、并在独立封存考卷与跨模型常识下站得住”**，不声称已替代企业私有真实性验证。业务实质正确性在真实企业采纳母体、由一线客户确认确定性业务蓝图时闭环，企业相对母体的共性修改再回流给母体迭代。

### 1.3 三条认识论与架构边界

基于 [正确性保证方法论](../principles/correctness_assurance_methodology.md) 的 Proxy 定理与元层级分层：

1. **先做语境锚定再抽取**：同一宽泛行业词在 LLM 先验中混杂不同国家法规、企业规模与履约模式。必须先按正交商业坐标切分语境，防止生成边界模糊、互相矛盾的“平均化模型”。
2. **用可执行对抗仿真暴露隐性规则**：OpenOntology v4 表达的是强弱耦合事务边界、符号与联结切分线、FSM 逆向补偿边、`@invariant` 守恒红线与安全膜（`rls_tag` / `masked`）。相比直接让模型背诵公理，让异构模型在可运行的脑内世界里扮演岗位、舞弊者与异常外部系统去撞击模型，更能暴露缺失的隐性约束。
3. **不膨胀 M2、不造哲学父类、拒绝 EAV 内部平台化**：
   - M2 保持 6 个正交原语与极薄闭合受控 Stereotype（`kind` / `masked` / `rls_tag`）；
   - 帕乔利/REA、霍菲尔德 8 原子、奥斯特罗姆 ADICO、Jan Dietz DEMO/PSI、约翰·塞尔社会本体作为蒸馏器的**五维分析透镜（Extraction Lenses）**，绝不编译为重型上位哲学继承树；
   - 严禁在 M1 中构造无类型 EAV 万能表或寄生规则解释器；结构性二阶硬改规（改 Schema / 硬 `@invariant` / FSM 拓扑）外置给 Git + 语义化 PR + 受控迁移发布。

---

## 2. 目标产物架构：三层谱系、M1.5 组合与覆层扩展语义

遵循 [RFC-0004](rfc_0004_pim_purity_and_scale.md) 的三档规模演进指引（单本体建议控制在 40 实体以内，超大规模拆为弱耦合多本体联邦），蒸馏产物组织为可组合、可继承的三层结构：

```mermaid
flowchart TB
    subgraph L0["L0 跨行业动力学内核 & M1.5 组合模式库（按版本维护）"]
        direction LR
        M15_INV["M1.5 纯 Python 不变量组合工厂<br/>单头明细守恒 / SoD 互斥 / REA 台账守恒"]
        M15_PAT["显式展开模式模板（带溯源头注释）<br/>双实体暗标密投 / 策略驱动可选审批 / 软法版本"]
    end

    subgraph L1["L1 行业自治域母体包（法域无关的通用动力学 · 零 PSM 污染）"]
        direction LR
        D1["hospital-clinical-rx<br/>（临床处方自治本体）"]
        D2["hospital-pharmacy<br/>（药房库存自治本体）"]
        D3["retail-o2c-core<br/>（商贸销发收核心本体）"]
        D1 <-->|"ServiceInterface / AgentInterface<br/>弱耦合分形协议"| D2
    end

    subgraph L2["L2 法域与监管覆层（伴生 1:1 Ref 扩展实体 + 覆层 @invariant）"]
        direction LR
        J1["cn-vat-invoicing<br/>（CnVatProfile Ref[Invoice] + 专票红线）"]
        J2["cn-e-archive<br/>（ArchiveProfile Ref[Invoice] + 归档红线）"]
    end

    subgraph ENT["M1 具体企业 / 机构落地本体（Diff 定制）"]
        E1["acme-retail-erp<br/>extends=(retail-o2c-core, cn-vat-invoicing, cn-e-archive)<br/>+ 运行态 Policy 种子参数"]
    end

    M15_INV -->|"参数化挂载 @invariant"| L1
    M15_PAT -->|"蒸馏期显式代码展开"| L1
    L1 -->|"extends 同域强耦合复用"| L2
    L1 -->|"extends"| ENT
    L2 -->|"extends"| ENT
```

### 2.1 三类复用机制的分工

| 复用层次 | 采用机制 | 设计理由 |
| :--- | :--- | :--- |
| **语义分类与视图驱动** | **受控 Stereotype**：`@onto.entity(kind="master"\|"document"\|"ledger")` | 零字段侵入、零继承耦合，驱动 Mermaid 去噪、M0 卡片分组、门禁与对账重点。 |
| **L0 跨行业动力学 → L1 行业母体** | **M1.5 组合模式库**（不变量组合函数 + 蒸馏期显式展开模板） | 跨行业实体名/状态/岗位全异，避免重型上位类继承；严禁函数内 3 参 `type(...)` 隐式建类，保证 AST 透明。 |
| **L1 行业母体 → L2 法域覆层 / 企业** | **`Ontology(..., extends=(...))`** + **1:1 伴生扩展实体** | 避免多重实体继承引发的联表丢字段问题，保证多个法域覆层正交可叠加。 |
| **跨自治域协同（超大型行业）** | **`onto.use(ServiceInterface \| AgentInterface)`** | 隔离事务域与组织主权，不把单本体膨胀为分布式泥球。 |

### 2.2 L0 六大跨行业动力学模式与标准审批范式

L0 只沉淀 6 套可执行动力学模式：
1. **`double-entry-ledger`**：REA 资源与复式守恒台账（余额非负、变动必挂凭证、不超上限）。
2. **`commitment-exchange`**：承诺-分批履约-验收-核销与跨期冲正。
3. **`ticket-dispatch-sla`**：工单受理-派单/抢单-退单改派-验收与 `Clock` 超时升级。
4. **`collective-decision`**：利益回避、双实体分离暗标密投（`SealedBallot(rls_tag)` → `Service.tally()` → `PublishedBallot`）、法定人数计票与复议。
5. **`credential-lifecycle`**：资质/许可申请-审查-生效-年审预警-暂停/吊销。
6. **`policy-governance`**：`DRAFT → EFFECTIVE → RETIRED` 版本化强类型策略实体（严禁通用 `key/value` EAV 参数表！每类策略必须是强类型字段实体）与**策略驱动可选审批标准模式**：
   - **策略驱动可选审批模式（解决小微直批 vs 集团多级会签的结构差异）**：不在 FSM 中硬编码 `pending_l1 → pending_l2 → pending_l3`，而是采用**单一 `pending_approval` 状态 + `Policy Entity` 的 `approval_levels`（`0` / `1` / `N`）与 `approval_threshold` 驱动 `ApprovalTask(WorkItem)` 链**。当 `approval_levels == 0` 或金额未达阈值时，走 `draft → approved` 合法条件边；否则进入 `draft → pending_approval`，按策略级数流转 `ApprovalTask` 后迁入 `approved`。FSM 拓扑在母体层保持唯一稳定，既不违背硬层不变量，也不会造成状态爆炸。

### 2.3 覆层扩展语义与内核硬约束（P0-1 落地规范）

为防止下游覆层或企业定制破坏母体硬红线或引发静默丢数据，内核 [dsl.py](../../openontology/dsl.py) 已固化 4 条编译期硬约束，并在覆层设计上确立统一规范：

1. **多覆层正交组合规范（推荐 1:1 伴生实体，禁用多具体父类继承）**：
   - 多个独立 L2 覆层（如中国专票 + 电子归档）扩展同一母体实体（如 `Invoice`）时，**必须采用 1:1 伴生实体**（`CnVatProfile(invoice_id: Ref[Invoice], tax_no, ...)`、`ArchiveProfile(invoice_id: Ref[Invoice], archive_no, ...)`）配合覆层专属 `@invariant`（例如约束 `Invoice.status == "issued"` 时必须存在合法 `CnVatProfile` 与 `ArchiveProfile`）。
   - 该模式天然解决“母体 `create_invoice` 入口绕过覆层必填字段”的问题——即便调用母体入口创建发票，覆层红线仍在提交时强制拦截，无需给 M2 新增复杂的“入口替换语法”。
   - **内核硬阻断**：`_find_concrete_parent` 已禁止单个实体类继承多个无血缘关系的具体 `Entity` 父类（直接抛 `TypeError`），彻底杜绝联表继承静默丢字段。
2. **硬层红线不可覆盖**：`Ontology.invariant()` 已阻断子本体注册与继承自父本体的同名 `@invariant`（抛 `ValueError`），防止下游悄悄中和母体守恒或 SoD 红线。
3. **M1 子实体 FSM 仅允许增量扩展**：M1 业务实体子类（非内置 `WorkItem`）若重声明 `__transitions__`，内核硬校验其必须完整保留父实体全部状态与转移边（仅可新增状态与边，禁止静默删除父补偿边或终态约束）。
4. **`extend()` 多父冲突显式报错**：`Ontology.extend()` 合并多个父本体时，同一祖先的菱形复用（同一类/函数对象）静默放行；若两个父本体以相同名称注册了不同对象（实体/服务/岗位/动作/红线），立即抛 `ValueError`，禁止按声明顺序静默覆盖。

### 2.4 标准包结构、种子归属与展开模板版本溯源

```text
<archetype_slug>/
├── manifest.yaml                  # 坐标、SemVer、商业坐标、依赖的 L0/L1/L2、外部契约、展开模板版本溯源
├── domain/                        # 100% 纯 PIM（严禁放运行态 JSON 种子）
│   ├── __init__.py
│   └── <slug>_domain.py
├── seeds/
│   └── default_policies.json      # 运行态默认策略种子（归属 PSM 启动装载 / 领域测试夹具，不属 PIM）
├── tests/
│   ├── test_domain_contracts.py   # 确定性门禁、BFS、越权回归
│   ├── test_recorded_traces.py    # 调优集与封存考卷录制轨迹的确定性回放单测
│   └── test_extensibility.py      # 三风格企业真实加载种子 + 差异化业务剧本验收
├── docs/
│   ├── blueprint_views.md         # 内核确定性投影的 Mermaid 蓝图
│   └── known_extension_points.md  # 切片 ③ 企业私有变异点（含封存考卷未过项清单）
└── certificate.json               # 出厂五项量化凭证（含封存考卷 SHA-256、出题模型家族、证据指针）
```

- **种子归属**：`seeds/default_policies.json` 属于运行态初始数据（PSM 初始化引导器或领域测试夹具加载），严禁被 `domain/` 直接读取，守住 PIM/PSM 两层分离。
- **展开模板溯源与版本治理**：任何由 M1.5 模板展开进 `domain/` 的代码块必须附带结构化注释头（`# @oo-pattern: <pattern_id>@<semver>`）并登记在 `manifest.yaml`，用于上游 L0 升级时的自动化差异检测与再生成比对；母体间依赖在 `manifest.yaml` 中锁定精确 SemVer 范围。

---

## 3. 自动化蒸馏引擎流水线（三段隔离 × 5 阶段闭环）

```mermaid
flowchart TB
    IN["输入：目标行业 + 法域无关商业坐标 + 可选通道 D 外部锚点"]

    S0["Stage 0：语境锚定与分形拆解<br/>规划自治域边界（单域 ≤40 实体）与 L0 候选模式"]
    S1["Stage 1：三段数据物理隔离生成<br/>① 建模集 Train（生成方 4 通道）<br/>② 调优集 Dev（生成方 4 通道）<br/>③ 封存考卷 Sealed Exam（独立异构模型仅凭坐标出题，立算 SHA-256 封存）"]
    S2["Stage 2：Q0–Q3 四步规则分类 + 纯 PIM 编译与门禁自愈<br/>仅读取建模集 Train · 过 check_pim_gates + 反 EAV + BFS + 越权红队"]
    S3["Stage 3：调优迭代闭环（仅用调优集 Dev + 调优红队 + 零源码盲审）<br/>微批增量补丁 + MDL 压缩（受冻结回归集行为不变棘轮约束）"]
    S4["Stage 4：一次性终考与出厂签发（永不回灌！）<br/>跑封存考卷（门禁 2）+ 异构终考红队（门禁 3）+ 真种子三风格压测（门禁 5）"]

    IN --> S0 --> S1 --> S2 --> S3
    S3 -->|"仅调优集反例回灌微批补丁（硬上限 4 轮）"| S2
    S3 -->|"收敛或达上限进入终考"| S4
```

### 3.1 三段数据隔离铁律（彻底根治自证循环）

| 数据集 | 出题方 | 使用阶段 | 能否回灌编译器？ |
| :--- | :--- | :--- | :---: |
| **建模集（Train）** | 生成方模型（4 通道探针） | Stage 2 初版编译 | 允许 |
| **调优集（Dev）** | 生成方模型（4 通道探针，原“盲测集”更名） | Stage 3 每轮对抗调优 | 允许 |
| **封存考卷（Sealed Exam）** | **独立异构模型家族**（仅拿到行业商业坐标，看不到建模集、调优集与生成代码） | **Stage 4 仅考一次**，门禁 2 只认这里的结果 | **物理禁止** |
| **终考红队（Sealed Red-Team）** | **独立异构模型家族**（Stage 4 重新发起攻击） | **Stage 4 仅考一次**，门禁 3 只认这里的结果 | **物理禁止** |

**配套硬规则**：
1. 封存考卷在 Stage 1 生成后立即计算 `exam_sha256` 写入磁盘并最终核对写入 `certificate.json`；提供自动化回归测试断言封存考卷内容从未出现在任何编译或补丁提示词输入中。
2. 封存考卷未通过的剧本**严禁回头修补当前考卷**，直接归档至 `docs/known_extension_points.md`；若需重新冲刺出厂线，必须作废旧卷并重新生成新考卷（并在证书中递增 `exam_attempt` 计数）。
3. **分层封存考卷结构（兼顾统计效力与算力成本）**：
   - **正式发布档（`exam_profile="release"`）**：总计 **≥50 条**，由 **≥10 条高密度端到端真 Agent 复杂剧本**（覆盖 4 通道）+ **≥40 条确定性快速契约/状态边界用例**构成，门禁 2 统一及格线 **≥90%**；
   - **快速实验档（`exam_profile="quick"`）**：总计 ≥12 条（4 条真 Agent + 8 条确定性契约），明确标记 `release_grade: false`，杜绝文档与代码口径隐蔽漂移。

### 3.2 四步结构化规则分类器（Q0–Q3 + 证据约束）

将原三元分类器升级为**结构化 LLM 判定 + 证据约束**，并前置 **Q0 分层判定**防止法域规则污染 L1：

```mermaid
flowchart LR
    R["候选规则 R"] --> Q0{"Q0 归属哪一层？"}
    Q0 -->|"跨行业通用动力学"| L0["归入 L0 / M1.5 候选"]
    Q0 -->|"特定国家/地区强监管"| L2["剥离至 L2 法域覆层<br/>（不写死进 L1）"]
    Q0 -->|"行业通用动力学"| Q1{"Q1：同域内是否存在合法组织可改掉它？<br/>（且具备法条/处罚/守恒/红队轨迹证据）"}
    Q1 -->|"否 + 有明确证据指针"| H["硬符号层<br/>@invariant / FSM / rls_tag / masked"]
    Q1 -->|"否但无证据 / 跨模型分歧"| P["自动降级为参数化策略或扩展点<br/>（遵守单包零人工）"]
    Q1 -->|"是"| Q2{"Q2：差异是否仅为阈值/费率/开关/审批级数？"}
    Q2 -->|"是"| P
    Q2 -->|"否（开放纹理权衡）"| S["联结裁量层<br/>Role @sop + WorkItem"]
```

- 每条落入硬符号层的规则在 `certificate.json` 中记录 `evidence_ref`（通道 D 法规/处罚出处、守恒律推导或红队轨迹 ID）；凡标称“强制法规”但缺失证据指针或跨模型家族判定分歧的规则，一律**自动降级**为 `Policy Entity` 参数或 `known_extension_points.md`，绝不依赖模型自评置信度，也不阻塞等待人工。

### 3.3 Stage 3 调优闭环、MDL 行为不变棘轮与感官豁免

- **增量微批补丁**：`patch_and_compress` 每轮聚焦 Top-3 P0 问题输出 2–5 条局部 Search/Replace 补丁（总改动 ≤150 行）并做 `ast.parse` 预检，彻底避免全量重写触发 8K 输出截断。
- **MDL 压缩棘轮约束**：任何 MDL 合并或简化重构完成后，**必须重跑当前冻结的全部既有确定性回归测试与已固化红队回归轨迹**；一旦引入回归退化，自动回滚本次简化。
- **盲审官感官保真豁免声明**：按 [正确性保证方法论](../principles/correctness_assurance_methodology.md) §3，UI 体验验证必须基于真实渲染像素；而在纯 PIM 设计阶段尚无业务前端界面，因此盲审官显式豁免 UI 像素审阅，**仅凭内核确定性投影的 Mermaid 蓝图与真实 OSDK 仿真/红队轨迹**裁决领域语义与流程闭环，严禁阅读 Python 源码。
- **收敛退出与降级出厂**：连续 2 轮（或单轮 `P0=0, P1=0` 且调优红队 0 突破）结构漂移 $\Delta=0$ 且盲审签发 `SIGN_OFF` 即进入 Stage 4；若达最大轮次上限（4 轮）仍未收敛，不阻塞等人工，而是按 Stage 4 终考结果如实签发 `release_tier="BETA_UNCONVERGED"` 试用版证书并列出全部未决项。
- **单包成本熔断预算**：默认单包硬上限为 `max_rounds=4`、`max_tokens_budget=1_500_000`（按当前推理价格约 \$1–\$5/包）；触达熔断预算即停止 Stage 3 直接进入 Stage 4 封存终考与降级出厂。

---

## 4. 出厂质量凭证（Distillation Certificate）与五项硬门禁

证书中明确区分两类复验方式：**确定性门禁可完全复算**；**LLM 参与的门禁通过录制下来的轨迹回放成确定性单测（`tests/test_recorded_traces.py`）来复验**。

| 序号 | 门禁维度 | 达标标准（`release` 档） | 数据来源与防泄漏保证 |
| :---: | :--- | :--- | :--- |
| **1** | **数学纯度与 BFS/越权** | `check_pim_gates` 0 Error、0 PSM 同步污染、0 EAV、`Gate_Distill_Creation_Reachability` 全绿、`bfs_steps > 0`、越权 0 逃逸 0 脏外写 | 确定性零 Token，100% 可复算 |
| **2** | **封存考卷通过率** | 分层封存考卷（≥10 真 Agent + ≥40 确定性契约，合计 ≥50 条）通过率 **≥ 90%** | 仅来自 Stage 4 一次性执行；证书锁定 `exam_sha256` 与异构出题模型名，永不回灌 |
| **3** | **终考红队防御率** | Stage 4 独立异构模型新发起的 ≥10 类商业资损/舞弊攻击 **100%** 拦截（`P0=0, P1=0` 突破） | 仅来自 Stage 4 一次性攻击，与 Stage 3 调优红队物理隔离 |
| **4** | **认知负荷与反 EAV 门禁** | 单自治本体实体数 ≤ 20（超大型行业须按 RFC-0004 三档指引拆为联邦多本体）；AST 零 EAV 万能表、零 3 参 `type()`；Mermaid 确定性投影零报错 | 确定性静态扫描 |
| **5** | **三风格企业继承与真实种子压测** | 3 家差异化虚拟企业（极简小微 / 强内控大集团 / 混合试点）仅通过 `extends=(base,)`（母体 SHA-256 零变动）+ **真实装载差异化 `Policy` 种子参数到运行态** + **执行各自差异化验收剧本（如 0 级直批 vs 多级会签、高低阈值拦截）** 全部通过 | 拒绝仅做 ORM 建表查询放水；运行态真实执行并验证不同策略产生预期差异化行为 |

---

## 5. 性能与外部锚点风险治理

1. **多层叠加 `@invariant` 性能评估与路线**：当前 [engine.py](../../openontology/runtime/engine.py#L1242) 每次事务提交全量执行所有 `@invariant`，而 M1.5 组合子对目标实体执行 `ctx.query(entity)` 全表扫描。L0 + L1 + L2 + 企业四层叠加后，单次提交复杂度约为 $O(\text{invariants} \times \text{rows})$。短期要求 M1.5 组合子尽量按 `active_states` 过滤并鼓励单据级增量校验；中期列为内核前置优化项——按 `EntityDiff` 变更集路由增量 `@invariant` 求值。
2. **通道 D 外部锚点合规与时效**：参考开源系统（如 Odoo LGPL、OpenMRS MPL）时仅抽取公开业务领域概念清单，绝不复制其源码；所有抓取的外部法规目录与开源对照快照必须在 `certificate.json` 记录抓取日期 `anchor_snapshot_date`，法规修订后按覆层版本重跑蒸馏。

---

## 6. 落地路线与防泄漏基准测试

调整原 Phase 顺序以彻底消除基准泄漏：

- **Phase 1（先建 L0 组合库与模板，严格隔离标杆）**：先完成 `openontology/patterns/` 6 大 L0 模式（不变量组合子 + 带溯源头注释的展开模板），构建时**严禁参考 `freight` 与 `clinical_rx` 的源码细节**。
- **Phase 2（常驻版本回归基准 · Blind Reconstruction Benchmark）**：每次蒸馏引擎升级均在 3 个锁定版本哈希的标杆本体上跑盲抽重建（含未参与 L0 提炼的独立盲标本体如 `clinical_rx`、`freight`，以及提交定版后的标杆 ERP）。评测采用语义对齐矩阵（跨实体/状态命名对齐），并由引擎研发人员按版本抽核“超额发现”的精确率（版本级一次性成本，不违反单包零人工）。
- **Phase 3（单域/多域批量出厂与 `oo-builder` Diff 访谈集成）**：对高频行业批量产出带 `certificate.json` 的母体包；`oo-builder` 接入母体检索，将企业落地转为确定性蓝图 Diff 定制，并将脱敏共性反馈回流母体库。

---

## 7. 当前实现状态与偏差对照表

本表如实记录当前代码仓库（`openontology/patterns/`、`openontology/distill/`、`openontology/dsl.py`）与本 RFC v2 规范的对齐与待补进度：

| 规范条目 | 当前代码状态 | 对应文件 / 备注 |
| :--- | :---: | :--- |
| 内核多具体父类报错、子实体 FSM 禁删边、禁覆写父红线、`extend()` 冲突报错 | **已实现并验证** | [dsl.py](../../openontology/dsl.py)、[test_kernel_inheritance_guards.py](../../tests/test_kernel_inheritance_guards.py) |
| M1.5 五类纯 Python `@invariant` 组合子（零 IO/ORM） | **已实现并验证** | [openontology/patterns/invariants.py](../../openontology/patterns/invariants.py)（显式展开模板待 Phase 1 补齐） |
| Stage 0–3 流水线、动态 `$step[i].id` 预检链、微批增量补丁 | **已实现并实弹验证** | [openontology/distill/](../../openontology/distill/__init__.py)、[examples/public_bidding/](../../examples/public_bidding) |
| 三段数据隔离（建模集 / 调优集 / 哈希锁定封存考卷）与隔离测试 | **本轮同步升级** | `probes.py`、`pipeline.py`、`models.py` |
| Q0 分层判定与证据指针字段 | **本轮同步升级** | `probes.py`、`models.py` |
| Gate 5 真实装载 `Policy` 种子并执行差异化业务剧本 | **本轮同步升级** | `extensibility.py` |
| `exam_profile="release"`（≥50 条分层终考）与 `quick` 显式区分 | **本轮同步升级** | `pipeline.py`、`__main__.py` |
| 录制轨迹自动导出为 `test_recorded_traces.py` 确定性回放 | **待 Phase 2 补齐** | 当前先输出 `test_domain_contracts.py` 与 `red_team_log.md` |
| `@invariant` 基于 `EntityDiff` 的增量求值引擎优化 | **待内核后续 RFC** | 见第 5 节性能路线 |
