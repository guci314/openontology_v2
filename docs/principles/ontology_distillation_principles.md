# OpenOntology 本体论蒸馏原理（Neuro-Symbolic Ontology Distillation Principles）

- **文档定位**：阐述从大语言模型（LLM）高维连续权重中自动化提取、编译、对抗证伪并沉淀为可执行纯 PIM 领域本体的第一性原理、认识论边界、三阶段架构与实战工程不变量。
- **关联文档**：
  - [architecture.md](../architecture.md)（OpenOntology v4 2×2 神经-符号核心架构）
  - [enterprise_ontology_paper.md](enterprise_ontology_paper.md)（企业本体的形式化本质、三元状态空间与通用界面存在性定理）
  - [integration_principles.md](integration_principles.md)（跨系统与多世界模型实例集成架构原理）
  - [correctness_assurance_methodology.md](correctness_assurance_methodology.md)（神经-符号双循环软件正确性保证方法论）
  - [rfc_llm_ontology_distillation.md](../rfcs/rfc_0005_llm_ontology_distillation.md)（RFC-0005 离线蒸馏引擎工程设计规范）

---

## 一、总纲：从联结主义权重到可执行领域一般语言

### 1.1 为什么传统知识图谱走不通，而「本体蒸馏」成立？

长期以来，企业与政务数字化面临两难困境：手工构建领域模型成本极高、周期动辄数月；而用 NLP 或 LLM 抽取出来的传统知识图谱（静态实体—关系三元组 `SPO`）虽然构建快，却只能做检索问答，**无法驱动真实业务运行**。根本原因在于：

1. **静态三元组没有动力学**：知识图谱能记录“供应商—签订—采购订单”，却无法表达“未通过三单容差校验的发票严禁清减 GR/IR 暂估，也不得生成可支付应付账款”；
2. **没有权责与制度边界**：无法表达制单与审批职责分离（SoD）、跨人实名收件箱隔离、敏感底价脱敏防侧信道以及已关账期间不可逆；
3. **无法证伪**：静态图谱没有可执行状态空间，模型产生的幻觉只能靠人工肉眼逐条审校，边际成本随规模线性爆炸。

OpenOntology 的本体蒸馏针对的是完全不同的目标对象——**企业、社会与政府组织的可执行领域本体**（现代工程意义上的莱布尼兹“领域一般语言”）。它不是百科名词网，而是一个由**双律约束的受控状态机**：
- **符号侧（客观守恒与制度边界）**：实体状态空间（`master` / `document` / `ledger`）、有限状态机（FSM）、复式与数量守恒红线（`@invariant`）、行级隐私隔离（`rls_tag`）与脱敏防侧信道（`masked`）、确定性服务契约（`Service` / `ServiceInterface`）；
- **联结侧（开放语义与主体意志）**：受控业务岗位（`Role`）、自然语言操作指引（`@sop`）、意志目标函数（`@objective`）以及跨组织人类/外部终端协作契约（`AgentInterface` + `WorkItem`）。

### 1.2 统一神经-符号相变公理（Phase-Transition Law）

大语言模型的参数权重中，以分布式概率方式有损压缩了人类数百年积累的会计学、法理学、制度经济学、企业工程与各行业合规常识。OpenOntology 本体论蒸馏建立在一条**神经-符号相变公理**之上：

> **本体蒸馏绝不是“让 LLM 一次性生成一段业务代码”，而是以符号侧的数学门禁、对抗红队、物理隔离考卷与真实界面黑盒证伪作为外部势场，迫使 LLM 权重中处于叠加态的连续行业先验发生受控相变——依次经历「语境坍缩 → 正交探针激发 → Q0–Q3 规则分流 → 符号编译自愈 → 对抗证伪与奥卡姆压缩 → 真实世界黑盒签收」，最终结晶为低熵、可执行、可组合、可审计的纯 PIM 行业母体包。**

```mermaid
flowchart LR
    W["LLM 连续权重\n高维叠加态行业先验"] --> S0["语境坍缩\n锚定法域/模式/自治域"]
    S0 --> S1["四通道正交探针\n逼出守恒/舞弊/异常/法规"]
    S1 --> S2["Q0-Q3 规则分流\n硬符号 / 软政策 / 联结SOP"]
    S2 --> S3["纯 PIM 符号编译\n确定性门禁自愈"]
    S3 --> S4["三段隔离对抗演化\nDev + 红队 + 零源码盲审"]
    S4 --> S5["封存终考 + 扩展压测\nCertificate 五大门禁"]
    S5 --> S6["AI-FDE 运行态接线\n双世界波普尔对账"]
    S6 --> S7["零剧透浏览器黑盒验收\nX光 + Meta-Auditor SIGN_OFF"]
```

### 1.3 五条不可逾越的认识论与架构边界

在启动任何行业的蒸馏之前，必须诚实划清“能蒸什么、绝不能蒸什么”的五条红线：

1. **先验覆盖度边界定律**：自动化蒸馏只对**高先验密度**的公共与通用行业领域成立（如复式会计、采购三单匹配、信用与 ATP 履约、BOM/MRP/质检、政府采购招投标、财政专项资金、工商登记、税务发票、资金清算、商事仲裁等）。具体企业的私有暗规则、历史特殊豁免与老旧系统私有字段**并不存在于 LLM 权重中**，绝不能幻想靠蒸馏无中生有，而必须通过**母体继承（`extends`）+ 政策参数种子 + 人类专家差异确认（Diff-based Elicitation）**落地。
2. **反自证循环定律**：同一模型若既写业务代码、又出测试题、又自己打分，必然落入高度一致的“集体幻觉自证”。蒸馏体系必须通过**三段物理数据隔离（Train / Dev / Sealed Exam）**、**零源码盲审**、**独立只读 Meta-Auditor** 以及**真实浏览器物理渲染验收**，在结构上彻底斩断自证循环。
3. **语义开放纹理不可强行符号化**：真实组织中大量规则属于开放纹理裁量（如重大异常原因核实、让步特采权衡、争议证据说理）。强行把这类规则编译成冗长僵化的 `if-else` 或自建动态规则表（EAV / Inner-Platform 反模式），只会摧毁本体的可理解性与泛化力——它们必须保留在联结侧（`@sop` + `WorkItem`）。
4. **单包认知上限与分形边界律**：单个自治本体必须保持在可形式化验证与人类可读的复杂度上限以内（核心业务实体原则上 $\le 20$ 个）。像 SAP S/4HANA 这样覆盖财务、采购、销售、制造的大型系统，**绝不能揉成单文件硬蒸**，必须拆解为正交命名空间的自治子域并行蒸馏，再通过菱形安全 `extends` 与跨模块 ACID 联账层总装。
5. **PIM 业务纯洁性与零样板污染律**：蒸馏产物必须 100% 剔除遗留 IT 同步字段（`external_id`、`sync_status` 等，归 PSM 运行态透明托管）；同时蒸馏引擎自身必须 100% 行业中立，严禁在通用提示词中夹带任何特定行业的模板偏置。

---

## 二、打破叠加态：语境坍缩、五维透镜与四通道正交探针

### 2.1 为什么直接问 LLM “建模某行业”必然产出平庸 CRUD？

同一个行业词（例如“采购”或“财务”）在 LLM 权重中叠加了中国《企业会计准则》与美国 GAAP、央国企强审计流程与十人初创公司流程、离散制造与纯贸易商的混合分布。无约束直接提问，LLM 会自然收敛到最大似然的“最小公分母”——几张平庸的增删改查表，丢失全部核心守恒律、审批分权与异常回滚路径。

### 2.2 Stage 0：语境坍缩与 L0 动力学模式锚定

蒸馏引擎在生成任何代码前，先执行 **Stage 0 语境坍缩（Context Stratification，实现于 [probes.py](../../openontology/distill/probes.py)）**：
- **锚定唯一自治原型**：锁定唯一法域、交易/经营模式、单自治域焦点边界（6–15 核心实体），将跨组织接口明确切分为**确定性机器接口（`ServiceInterface`）**与**人类/外部组织协作者终端（`AgentInterface`）**；
- **映射 L0 跨行业动力学模式**：识别该行业由哪几类底层动力学组成——复式守恒台账（`double-entry-ledger`）、承诺履约与跨期冲正（`commitment-exchange`）、工单派发与超时升级（`ticket-dispatch-sla`）、多方程序正义裁决（`collective-decision`）、资质生命周期（`credential-lifecycle`）、版本化软法治理（`policy-governance`）。

### 2.3 五维分析透镜（思维脚手架，而非空壳哲学父类）

蒸馏引擎将五套经典社会与企业理论编译为**抽取提示透镜**（绝不在代码中造 `Resource`/`Event` 空壳基类导致过度抽象，具体实体全部使用真实行业名词）：

| 分析透镜 | 理论来源 | 在蒸馏中负责逼出的核心结构 | 落盘的 OpenOntology 原语 |
|---|---|---|---|
| **经济守恒透镜** | 帕乔利复式记账 / REA 本体 | 哪些资金、库存、额度、工单成本不可凭空增减，每笔增减对应何种不可变商业凭证 | `kind="ledger"` + `kind="document"` + `@invariant` |
| **交接契约透镜** | Jan Dietz DEMO / PSI 理论 | 跨岗位、跨组织的“请求—承诺—交付—验收”边界与异步失败补偿 | `ServiceInterface` + `AgentInterface` + `WorkItem` |
| **法权分立透镜** | Hohfeld 8 原子法理学 | 谁有权变更关键状态、制单与复核互斥（SoD）、利害关系回避、二阶改规权边界 | `Role.allowed_actions` + SoD `@invariant` + 外部收件箱 |
| **制度语法透镜** | Ostrom ADICO 制度语法 | 主体（A）—道义必须/禁止/允许（D）—动作（I）—条件（C）—违规后果（O） | 参数化 `Policy` 实体 + 状态机前置守卫 |
| **制度事实透镜** | John Searle 社会哲学 | 区分真实商业/法定凭证（发票、收货单、放行单）与遗留 IT 影子字段（同步号、状态位） | 真实凭证进纯 PIM；同步影子字段严格放逐至 PSM |

### 2.4 Stage 1：四通道正交探针（专攻 80% 隐性复杂度）

正常快乐路径只包含约 20% 的领域知识，真正决定系统生死的 80% 规则藏在守恒冲突、舞弊套利、半程异常与法定红线中。Stage 1 并行发射**四条正交采样通道**（[probes.py](../../openontology/distill/probes.py)）：

1. **守恒流通道（`conservation`）**：追踪资金、余额、库存、额度、工单料工费的守恒流——测试足额预占、部分核销释放、借贷/数量 0.00 守恒与多单勾稽；
2. **舞弊与内鬼通道（`fraud_abuse` · 由强推理模型驱动）**：扮演最狡猾的内部员工与恶意对手——设计自制自审绕过 SoD、越权偷看脱敏字段与过滤侧信道、超容差/重复核销、向已关账期间或冻结主体过账、跳过质检/审批直接入库放行等 `must_reject=true` 攻击剧本；
3. **时序与半程异常通道（`temporal_partial`）**：专攻现实中最易爆雷的部分履约、短拣、红字退回冲销、外部接口异步超时/失败发件箱补偿、外部审批人拒单或超期改派兜底；
4. **法规与行业锚点通道（`regulatory_anchor`）**：结合法域强法条、行政处罚先例与行业准则，提取参数化政策阈值、法定年限/开关、脱敏字段边界与不同规模组织的合规差异点。

---

## 三、核心决策机理：Q0–Q3 四步三分法与防过度僵化

采样得到大量原始规则候选后，如果全部写死为 Python `if` 或 `@invariant`，母体包将丧失跨企业复用能力；如果全部丢给提示词，系统将丧失确定性安全底线。Stage 2A 通过 **Q0–Q3 四步结构化分类器**（[probes.py](../../openontology/distill/probes.py)）对每条规则做出精确分流：

```mermaid
flowchart TD
    R["候选规则 Candidate"] --> Q0{"Q0: 属于哪一层级?"}
    Q0 -- "通用公理" --> L0["L0 复用组合模式"]
    Q0 -- "法域强制法规" --> L2["L2 法域覆层 1:1 伴生实体"]
    Q0 -- "法域无关行业规律" --> Q1{"Q1: 物理/会计守恒或法定强红线?\n且具备明确 evidence_ref?"}
    Q1 -- "是 + 有硬证据" --> HS["hard_symbolic\n@invariant / FSM / masked / rls_tag"]
    Q1 -- "是但无证据引用" --> AUTO["自动降级保护\n防止模型臆造过度僵化硬规则"]
    Q1 -- "否" --> Q2{"Q2: 跨企业仅数值阈值/比例/开关不同?"}
    AUTO --> PE["policy_entity\n可配置 Policy 实体 + 运行态种子\n下游 @op 必须真实强校验"]
    Q2 -- "是" --> PE
    Q2 -- "否 (Q3: 开放纹理裁量/例外说理)" --> SOP["connectionist_sop\nRole @sop + @objective + WorkItem"]
```

这一分流机制包含两条至关重要的**零人工护栏**：
1. **无出处硬规则自动降级**：若分类器将某条规则标为 `hard_symbolic` 却给不出明确的守恒定律或法条证据（`evidence_ref` 为空），系统确定性地将其自动降级为可配置的 `policy_entity`，从源头防止蒸馏出的行业母体把某家企业的习惯误写成全行业死锁；
2. **禁止装饰性政策字段**：凡沉淀到 `Policy` 实体上的阈值、容差率、审批限额与强制开关，下游核心 `@op` 必须**真实读取并执行强拦截**，并由 Stage 4 Gate 5 三风格企业继承测试实盘验证“改参数即改变真实拦截行为”。

---

## 四、防自证双循环：三阶段工业化蒸馏与黑盒签收架构

OpenOntology 将“模型如何生成（离线 Stage A）”与“软件如何在真实世界被证明正确（运行态 Stage B + 黑盒 Stage C）”统一为一条硬编排流水线（实现于 [openontology/distill/pipeline.py](../../openontology/distill/pipeline.py) 与 [distill_and_accept.py](../../plugins/antigravity-openontology/skills/oo-distill/scripts/distill_and_accept.py)）。

### 4.1 Stage A：离线对抗蒸馏与三段物理数据隔离

Stage A 的目标是产出通过严格数学与架构门禁的**纯 PIM 大脑（`<slug>_domain.py`）**。为彻底杜绝“刷题过拟合”，Stage 1 产生的数据被物理切分为**永不交叉的三段**：

| 数据切片 | 产生方式 | 谁可见 | 谁物理不可见 | 作用 |
|---|---|---|---|---|
| **建模集 `Train`（70%）** | 四通道分层抽样 | Stage 2B 初始编译器 | — | 驱动首版纯 PIM 编译 |
| **调优集 `Dev`（30%）+ 调优红队** | 四通道分层抽样 + 独立红队任务 | Stage 3 脑内仿真、红队渗透与增量补丁器 | 初始编译器 | 在真实 `BrainSimulator` 上暴露逻辑欠表达与商业漏洞，驱动增量修复 |
| **封存终考卷 `Sealed Exam` + 终考红队** | Stage 1B 由独立考官模型并行生成并计算 `SHA-256` 哈希封存 | **仅 Stage 4 终考** | **全部编译器与补丁器物理隔离** | 签发 `certificate.json` 的最终及格裁决（严格 90% 阈值 + 红队 100% 拦截） |

Stage A 内部依次过三道防线：
1. **确定性编译自愈门禁**（[compiler.py](../../openontology/distill/compiler.py)）：
   - 纯 PIM 零 IO/ORM/同步字段检查 + AST 反 EAV/内平台检查；
   - **空库可达性门禁**：每个非 `WorkItem` 实体必须存在 `tx.add(...)` 建档路径，确保可从空白数据库走通全链；
   - **FSM 活性与边可达性门禁**：零死胡同状态，且每个目标状态在动作代码体中必须存在真实字面量赋值；
   - **M0 运维就绪度门禁**：所有 `WorkItem` 实例化必须带 `to_target` 与 `summary`、所有内部岗位必须带中文 `@sop(trigger=...)`、严禁 `datetime.now` 写入 `default_factory`；
   - **反跨领域模板污染门禁（`Gate_Distill_Domain_Template_Contamination`）**：拦截无关行业的模板符号泄漏；
   - **差分证伪器（`DifferentialFalsifier`）**：从空库执行 BFS 状态探索 + 越权角色红队攻击，要求 `adversarial_escapes == 0`、`dirty_external_writes == 0`。
2. **Stage 3 异构对抗演化 + 增量补丁 + MDL 压缩**：
   - 并行运行 `Dev` 脑内仿真（带 `$step[i].id` / `$Entity[0]` 动态主键预检链）与自治 OSDK 红队渗透；
   - **零源码盲审官（`BlindDomainJudge`）**：严禁读取 Python 源码，仅审阅确定性投影的 Mermaid 蓝图、概念摘要与仿真/红队轨迹，在宪法护栏保护下给出 `P0/P1` 缺陷与最小描述长度（MDL）精简建议；
   - 编译器仅以**局部 Search/Replace 原子补丁**修补并自动回滚失败改动，既消除长文件 8K 截断风险，又锁定不破坏已过门禁。
3. **Stage 4 封存终考 + Gate 5 三风格企业继承压测**（[extensibility.py](../../openontology/distill/extensibility.py)）：
   - 校验证书考卷 `SHA-256` 未被篡改后一次性执行 `Sealed Exam` 与终考红队；
   - 并行合成 3 家风格迥异的虚拟企业子本体（均通过 `Ontology(..., extends=(base,))` 继承母体，**校验母体源码 `SHA-256` 一字节未改**），真实加载 `POLICY_SEED_OVERRIDES` 并运行 `ACCEPTANCE_STEPS` 验证扩展点与差异化拦截真实生效；
   - 汇总结算 5 项硬门禁签发 [DistillationCertificate](../../openontology/distill/models.py)。

### 4.2 Stage B：AI-FDE 运行态装配与波普尔双世界同态验真

纯 PIM 大脑通过 Stage A 后，Stage B 由严格锁定在 `<output_dir>/{domain,runtime,tests}/` 范围内的 AI-FDE 完成“身体装配”：
- 打磨 M0 卡片体验（`Annotated[Ref[...], field(description="中文")]`、`Ref.where(...)` 下拉预过滤、清晰动词短语 docstring）；
- 为全部外部 `ServiceInterface` 在独立 `adapters.sqlite3` 中实现持久化幂等外部账本，为全部 `AgentInterface` 装配实名隔离人工收件箱（`handler=None`）与零信任对手方处理器，并装配 Post-Commit 回执中继与受控只读公开网关；
- 必须同时通过三道机器硬门禁：① 静态接线检查 `verify_wiring` 零未绑定目标；② **波普尔双世界同态对账探针（`CallableSnapshotProbe`）**验证大脑账套与外部持久化 SQLite 账本聚合 0.00 差额且物理写足迹 $\Delta S_{\text{ext}} > 0$（`CORROBORATED`）；③ 全套领域与运行态回归单测 + 6 道仓库架构边界门禁 100% 全绿。

### 4.3 Stage C：物理零剧透真实浏览器黑盒验收与 Meta-Auditor `SIGN_OFF`

后端确定性单测能证明接口契约，却证明不了**真实人类在渲染界面中的跨岗位串联、跨页签切换、时间与口径一致性、敏感字段脱敏视觉表现以及业务常识合理性**。Stage C 用 Python 代码硬锁了外循环验收的全部认识论边界（[distill_and_accept.py](../../plugins/antigravity-openontology/skills/oo-distill/scripts/distill_and_accept.py)）：

1. **物理零剧透隔离**：黑盒业务客户子 Agent 仅收到本地工作台 URL、纯中文业务目标与截图输出目录——**零源码路径、零 Python 标识符、零 Git Diff**；必须在真实浏览器中从零空库通过肉眼可见按钮与表单跑通黄金主链、法定红线负向拦截、外部收件箱跨人 0 待办隔离、对外公开服务台脱敏（含展开「原始数据」面板留证）与深色沙盘零污染，并亲自用 `read_file` 目视检查每张截图；
2. **先停机刷盘再账本 X 光**：黑盒客户完成后，流水线**立刻优雅关闭工作台进程**刷新 SQLite WAL 与释放文件句柄，随后对真实落盘数据库运行持久化 X 光对账（校验动作覆盖、外发 0 死信、双世界对账 0 差额）；
3. **独立只读盲区质询官（Meta-Auditor）**：运行在严格只读的 `research` 模式（零源码接触），综合审阅 Stage B 机器证明摘要、Stage C 持久化账本 X 光、黑盒客户报告并**逐张 `read_file` 目视核验全部实景截图**。依据动静分工原则（不因确定性单测已覆盖的冷门细枝末节逼浏览器空转，但对任何 P0/P1 业务、安全、脱敏或感官硬伤零容忍），签发 **`SIGN_OFF`** 或 **`VETO_BACKFILL`**（附 1–3 条纯中文业务补测线索）；
4. **平台防爆炸熔断与双层棘轮**：
   - 修复 Agent 被物理限制在 `<output_dir>/{domain,runtime,tests}/`；一旦定位到根因位于共享平台底座（`openontology/` 或 `plugins/`），必须立刻停止并返回 `PLATFORM_DEFECT_ESCALATION` 上报框架层统一修复，绝不在单行业上下文中私改底座；
   - 每修 1 个真实缺陷，必须在 `tests/` 落盘至少 1 条永久确定性回归单测（Double Meta-Ratchet），防止已修缺陷在后续演化中回潮；
   - 是否允许下轮复用上轮实单库做快速增量补测，由修复前后目录树真实 **SHA-256 哈希比对**确定性裁决（凡有任何文件改动或 P0/P1 失败一律重置空库重测）；
   - 严格 3 轮硬上限，绝不无限拉锯，超限如实暴露未闭环阻断项。

---

## 五、超大规模系统的分形蒸馏与菱形总装原理

当目标领域远超单自治本体复杂度（如全套 SAP S/4HANA 级企业 ERP，涉及 50+ 业务实体、160+ 动作、30+ 条跨部门红线与多套外部系统）时，OpenOntology 蒸馏采用**二阶分形总装架构**：

```mermaid
flowchart TB
    subgraph B1["第 1 批：正交命名空间子域并行蒸馏 + 各自独立 SIGN_OFF"]
        M1["erp_fi_co\nFi/Co/Fa · 13实体 8红线\n统一日记账/清账/固定资产"]
        M2["erp_mm\nMm* · 11实体 5红线\n采购/MIGO暂估/三单校验"]
        M3["erp_sd\nSd* · 12实体 8红线\n授信/ATP/PGI成本/开票"]
        M4["erp_pp_qm\nPp/Qm* · 18实体 7红线\n无环BOM/MRP/质检/结算"]
    end

    M1 --> U["第 2 批：erp_s4_unified 菱形安全总装\nextends=(erp_fi_co, erp_mm, erp_sd, erp_pp_qm)"]
    M2 --> U
    M3 --> U
    M4 --> U

    U --> OBYC["跨模块 ACID 联账引擎 (OBYC / VKOA)\nS4AccountDeterminationPolicy\nS4IntegrationPostingLink · S4OrderToMakeCase\n57业务实体 · 165动作 · 33红线 · 25岗位"]
    OBYC --> P4["四库统一波普尔对账 + 真实浏览器 SIGN_OFF\n总账借贷 0.00 · GR/IR 0.00 · 4外部库 CORROBORATED"]
```

这一范式的四个关键原理：
1. **正交命名空间前置约定**：在 Stage 0/1 输入中为各子域锁定清晰前缀（`Fi/Co/Fa`、`Mm`、`Sd`、`Pp/Qm`）与独立模块分组，保证 `Ontology.extend()` 严格无冲突校验（零实体、服务、岗位、接口、不变量撞名）；
2. **子域独立验真先行**：每个子域必须先独立走完 Stage A → B → C 并拿到 `SIGN_OFF`，将局部复杂度在子域边界内消化干净；
3. **总装层只做薄而硬的 ACID 跨模块联账**：总装层不重复造单据，而是在同一 `TxContext` 事务中将各子域的真实单据原子桥接至统一日记账（如 MM 收货同步记原材料与 GR/IR 暂估并补足 PP 车间原料库存；PP 质检放行与成本结算同步记产成品与差异并补足 SD 可售 ATP 库存；SD 发货开票同步记 COGS 与应收未清项；MM 三单校验清零 GR/IR 并记 PPV；红字冲销原子回滚跨模块账实）；
4. **多外部账本库统一波普尔对账**：总装运行态聚合全部子域的持久化外部 SQLite 账本库与 Post-Commit 回执中继，在一次真实浏览器全链验收中证明全公司借贷差额 `0.00`、GR/IR 净额 `0.00` 且全部外部库同态 `CORROBORATED`。

---

## 六、实战踩坑实录：从 11 个真实行业蒸馏中固化的六条工程铁律

以下六条机制并非纸面设想，而是我们在实盘蒸馏招投标、财政专项资金、四大中国公共权力机构（工商、税务、清结算、仲裁）与五包 SAP 级 ERP 集群过程中真实撞出故障并永久固化进代码与单测的工程铁律：

1. **防跨行业模板污染铁律**：早期编译器系统提示词中混入了招投标样板示例，导致蒸馏财务/采购/制造时模型照抄无关的投标实体。现已将提示词彻底行业去耦，并在 [compiler.py](../../openontology/distill/compiler.py) 固化确定性门禁 `Gate_Distill_Domain_Template_Contamination` 与单测棘轮。
2. **全局信号量防嵌套并发雪崩**：Stage 1/3/4 的内外层线程池在多行业并行扇出时容易产生 $4 \times 8 = 32$ 路并发放大，撞穿上游模型 429 限流。现由 [llm.py](../../openontology/distill/llm.py) 的 `BoundedSemaphore` 封顶单进程在途请求、[pipeline.py](../../openontology/distill/pipeline.py) 拆分嵌套线程预算，且 [distill_and_accept.py](../../plugins/antigravity-openontology/skills/oo-distill/scripts/distill_and_accept.py) 按多行业数量自动均分单行业并发度。
3. **多行业并发浏览器物理隔离**：桌面共享浏览器（`ego-browser`）为单窗口实例，多行业并发必然抢焦点串截图。现由 `_resolve_browser_execution` 硬规则保证：`ego-browser` 强制串行（并发 `1`），多行业并行自动切换为每行业独立无头 Playwright Chromium（`1440×900` 独立上下文）。
4. **先停机刷盘再快照 + 真实文件树 SHA-256 验真**：在工作台未关闭时直接拷贝 SQLite 库会引发 WAL 撕裂；轻信 Fixer 自报的 `files_modified` 会漏跑确定性门禁。现强制先优雅关闭工作台再执行 X-Ray 与快照拷贝，并以 `domain/runtime/tests` 真实目录树 SHA-256 比对裁决零代码改动。
5. **`uat_profile="release" | "fast"` 双档位守住抓虫深度**：实证表明最值钱的真实缺陷（如税务跨零点 UTC 与北京时间 UTC+8 导致三要素验真失败、多进程时钟倒流、公开台混出 B2B 接口、R1 修复引发 R2 界面死锁）往往出现在多岗位串联与跨页签深度实操中。因此正式母体签收默认使用 `release` 强推理模型深度验收，同时提供 `fast` 档位供开发期快筛。
6. **弱网代理防卡死与断点续跑**：针对不稳定代理环境，Stage A 自动附加 `--resume` 复用已落盘产物；Stage C 配备心跳观测、基于数据库体积与截图增量的空闲卡死检测，一旦断网自动销毁脏沙箱并洁净重试。

---

## 七、诚实的当前局限与演进边界

客观审视当前 OpenOntology 本体论蒸馏体系，仍有四项明确局限值得在后续版本持续攻克：

1. **低先验私有规则边界不变**：蒸馏解决的是“把行业 80% 通用骨架与法定守恒定律零手工成本地压进可运行母体”，无法取代具体企业最后 20% 私有特化规则的业务访谈与专家签字（这部分仍需 `oo-team` 专家协同模式承接）。
2. **跨模块总装桥接尚未全自动蒸馏**：目前单自治子域已实现全自动 Stage A→B→C 工业化生产，但像 `erp_s4_unified` 这样跨越 4 个子域的 OBYC/VKOA 自动过账桥接层与四库聚合探针，仍由架构师编写总装层后交由自动化 Stage C 闭环验真；后续可进一步探索“协议驱动的跨包联账自动合成”。
3. **重型总装的深度黑盒耗时与算力成本**：`release` 档位下，单行业全链蒸馏与多轮浏览器验收约需 30–60 分钟，57 实体四模块总装单轮全链浏览器实操约需 25–35 分钟；如何在不损失真抓虫力的前提下进一步压缩交互步数与模型成本仍是工程优化重点。
4. **标准库证书晋升仍在进行中**：[openontology_stdlib/registry.py](../../openontology_stdlib/registry.py) 中 22 个既有标准包目前除根包 `party_catalog` 为 `root` 外，其余 21 个尚未批量补齐 `oo-distill` 证书晋升为 `certified`；而已完成 `SIGN_OFF` 的 11 个标杆案例包目前存放于 `examples/` 目录，后续可按稳定度分级晋升入标准母体库。

---

## 八、源码实现与已 `SIGN_OFF` 实证索引

| 维度 | 核心路径 | 说明 |
|---|---|---|
| **离线蒸馏引擎（Stage A）** | [openontology/distill/pipeline.py](../../openontology/distill/pipeline.py) | Stage 0–4 全流程编排、三段隔离、并发预算拆分与证书签发 |
| **探针与三分法分类器** | [openontology/distill/probes.py](../../openontology/distill/probes.py) | 语境坍缩、四通道正交探针、独立封存考卷与 Q0–Q3 分类器 |
| **纯 PIM 编译与门禁群** | [openontology/distill/compiler.py](../../openontology/distill/compiler.py) | 反 EAV、空库可达性、FSM 活性、M0 就绪度、反模板污染与增量补丁 |
| **对抗仿真与盲审** | [openontology/distill/adversarial.py](../../openontology/distill/adversarial.py) | 动态主键链预检、脑内仿真、自治 OSDK 红队与零源码盲审官 |
| **扩展性压测（Gate 5）** | [openontology/distill/extensibility.py](../../openontology/distill/extensibility.py) | 三风格企业继承、母体零篡改校验与真实策略种子压测 |
| **全链硬编排工作流** | [plugins/antigravity-openontology/skills/oo-distill/scripts/distill_and_accept.py](../../plugins/antigravity-openontology/skills/oo-distill/scripts/distill_and_accept.py) | Stage A→B→C 硬编排、Playwright 物理隔离、停机 X-Ray、SHA-256 守卫与 Meta-Auditor 签字门 |
| **政务与公共权力实证（6 包）** | `examples/{public_bidding,fiscal_grant,cn_aic_samr,cn_tax_authority,cn_clearing_settlement,cn_arbitration}` | 覆盖招投标、财政专项资金、市场监管、税务发票、资金清算、商事仲裁，全部 `SIGN_OFF` |
| **SAP S/4HANA 级 ERP 实证（5 包）** | `examples/{erp_fi_co,erp_mm,erp_sd,erp_pp_qm,erp_s4_unified}` | 4 大核心子域并行蒸馏 + 四模块菱形安全总装与 4 外部账本库统一对账，全部 `SIGN_OFF` |
