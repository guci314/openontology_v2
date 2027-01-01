# RFC-0014：企业双态记忆内核——3×2 认知记忆对称模型、活态规范库与情景判例巩固闭环

- **编号**：RFC-0014
- **状态**：Implemented（Phase 1–3 已落地并入基线：决议 A = `KnowledgeDoc` 与 `EpisodeCase` 为内核内置一等 `Entity`；决议 B = 默认零写权限、经 `Role.allowed_actions` 显式授权；决议 C = `review_by_at` 过期默认黄灯告警；Phase 4 可插拔 `MemoryRetrieverAdapter` 协议与 Pre-Filter 硬守卫已就绪）
- **前置**：
  - [architecture.md](../architecture.md)（OpenOntology v4 七条架构宪法与六大架构边界门禁）
  - [RFC-0002](rfc_0002_v4_clean_metamodel.md)（极简元模型：`Entity` / `Service` / `Role` / `ServiceInterface` / `AgentInterface` / `WorkItem`）
  - [RFC-0010](rfc_0010_fractal_world_instance.md)（分形同构 `WorldInstance` 三接口与权威 CRL）
  - [RFC-0012](rfc_0012_public_role_counter_chat.md)（对外柜台与自然人私聊协议）
  - [RFC-0013](rfc_0013_neuro_symbolic_org_completeness.md)（神经-符号组织运行态完备性：多模态感知、`WorkItemGroup` 汇合栅栏与 `RoleLease` 自治主体入驻）
- **核心命题**：**企业的本质是员工不需要记忆力。** 员工（人类或临时拉起的 AI Agent）是无状态、可替换、可并发扩容的执行单元；组织的连续性与演化能力完全由 `WorldInstance` 内部的**双态持久化记忆（结构化符号记忆 × 非结构化联结记忆）**承载。

---

## 1. 问题陈述与第一性原理：3×2 认知记忆对称模型

### 1.1 OpenOntology v4 的第四组「符号 × 联结」对称缺口

回顾 OpenOntology v4 现有架构，我们在前三个维度上都已经实现了严格的符号主义与联结主义对称，唯独**企业记忆**长期偏科于结构化一侧：

| 架构维度 | 符号主义（确定性 · 因果律） | 联结主义（语义/概率 · 意志律） | 现行状态 |
| :--- | :--- | :--- | :--- |
| **执行与决策** | `Service` / `@action` / `@invariant` | `Role` / `@sop` / `@objective` | 已对称 |
| **对外边界** | `ServiceInterface` / `EventInterface` | `AgentInterface` / `public Role` | 已对称（RFC-0010/0012） |
| **异步协作** | `Outbox` / `@webhook` | `WorkItem` / `WorkItemGroup` | 已对称（RFC-0013） |
| **企业记忆** | **`Entity` + 不可变 `Ledger`** | **⚠️ 残缺**：仅存在写死在 Python 代码里的 1–2 句静态 `@sop` 与单据附件 `AttachmentRef` | **本 RFC 补齐** |

在真实的自举运行中（例如通过 RFC-0013 `RoleLease` 唤醒独立会话 `9c12a13d` 执行平台修复时），这一缺口直接暴露出三个结构性短板：
1. **规范文档游离于世界之外**：架构宪法（`docs/architecture.md`）、制度手册、验收规范以无管理的本地文件存在；一旦外部自治 Agent 遵循宪法第 3 条**物理零宿主机文件系统权限**远程入驻，根本无法读取企业规范。
2. **操作指引无法随业务活态演化**：`@sop` 是编译期代码字符串，业务主管或审计员无法在运行态修订发布新版操作口径，更无法承载分岗位、分区域、带版本链与审计留痕的企业规范手册。
3. **历史踩坑与判例无法组织化复用**：多轮对话（`CounterChat`）、待办回执与截图（`WorkItem`）、审计否决理由（`VETO`）散落在单据中，既缺乏提炼为「正面判例 / 反面教训」的机制，也没有向后续无状态上岗员工/Agent 精准投喂的受控通道。

### 1.2 认知科学 × 神经-符号企业记忆 3×2 完整矩阵

对照认知心理学 Tulving 记忆三分法（语义 / 程序 / 情景），一家完整企业的全部持久记忆严格落入以下 3×2 矩阵：

| 记忆类型 | 结构化 / 符号主义（精确、可计算、ACID） | 非结构化 / 联结主义（语义、可类比、供推理） |
| :--- | :--- | :--- |
| **语义记忆（Semantic）**<br/>*“世界是什么、有哪些普遍规律”* | **主数据**（`Entity(kind="master")`）<br/>+ 本体 Schema 与 `@invariant` | **`KnowledgeDoc`（概念/规范类）**<br/>架构宪法、制度政策、产品知识库、术语口径、定价原则 |
| **程序记忆（Procedural）**<br/>*“面对某类场景该按什么步骤办”* | **`@action` / `Service.@op`**<br/>+ 状态机 `__transitions__` / `SyncRule` | **静态 `@sop` + `KnowledgeDoc`（规程/手册类）**<br/>活态岗位操作手册（Playbook）、异常处理指引、沟通话术 |
| **情景记忆（Episodic）**<br/>*“某一次具体发生了什么、当时为何这么判”* | **`Document` / `Ledger` 实例**<br/>+ 不可变事件时间线（`ontology_ledger`） | **两层情景记忆**：<br/>① **热层原始轨迹**：`CounterChat` 对话、`WorkItem` 过程与多模态附件；<br/>② **温层核准判例 `EpisodeCase`**：故障复盘、客诉/谈判判例、架构评审纪要 |

> **法律类比**：结构化账本是**证据与财产登记簿**；`KnowledgeDoc`（语义）是**成文法典**；`SOP / Playbook`（程序）是**诉讼程序法**；`EpisodeCase`（情景）是**判例法（Case Law）**——法典和流程永远写不尽灰色地带，真正让老员工比新员工稳健的是脑子里沉淀下来的正反判例。

### 1.3 宪法与六大架构边界门禁（不可违背前提）

本 RFC 后续实现必须 100% 遵守 [architecture.md](../architecture.md) 与 `tests/test_architecture_boundaries.py`：
1. **Gate 1（PIM 纯净度）**：内置记忆实体声明放于纯 PIM 模块（零 `sqlalchemy` / 网络 / IO 导入），所有持久化检索、FTS、预算裁剪与权限过滤下沉至 `openontology/runtime/memory_store.py`。
2. **Gate 2（分层 DAG）**：严格保持 `errors → dsl/memory → runtime → serve/mcp`，零反向依赖或跨包私有导入。
3. **Gate 3（零行业硬编码）**：内核记忆原语 100% 领域无关，严禁出现软件工程、金融、医疗、零售等任何具体行业术语。
4. **Gate 5（防膨胀上限）**：`dsl.py`、`engine.py`、`_m0_worker.py`、`renderer.js` 仅留极薄挂钩，重逻辑全部拆入独立模块（`openontology/memory.py`、`openontology/runtime/memory_store.py`、`plugins/antigravity-openontology/ui/src/memory_drawer.js`）。
5. **宪法第 3 条（零宿主机穿透）**：所有文档与判例均经 OSDK / `/osdk/memory/*` / MCP 受控提供，绝不借文档读取之名向 Agent 开放宿主机路径访问。

---

## 2. 极简原语设计：两个正交内置实体 + 一条巩固闭环

为防止元模型膨胀，本 RFC **不发明旁路 Wiki 服务或独立无治理向量库**，而是沿用 RFC-0002 / RFC-0013 将 `WorkItem`、`WorkItemGroup` 定义为内核内置 `Entity` 的统一范式，新增 **2 个正交内置 `Entity`** 与 **1 条记忆巩固闭环**：

### 2.1 原语一：`KnowledgeDoc(Entity)` —— 活态语义与程序规范库

将企业内的非结构化**语义知识**与**动态操作规程**统一收口到同一套版本化实体，用 `doc_kind` 区分语义角色，共享同一套状态机、权限膜与审计账本：

```python
class KnowledgeDoc(Entity):
    """内置企业活态规范与知识文档（语义记忆 + 动态程序记忆）。"""

    __tablename__ = "ontology_knowledge_docs"
    __state_labels__ = {
        "DRAFT": "草稿编制中",
        "PUBLISHED": "已发布生效",
        "SUPERSEDED": "已废止替代",
    }
    __transitions__ = {
        "DRAFT": ("PUBLISHED", "SUPERSEDED"),
        "PUBLISHED": ("SUPERSEDED",),
        "SUPERSEDED": (),
    }

    doc_id: str = field(primary_key=True, auto_generate=True, id_prefix="DOC-")
    slug: str = field(index=True)                        # 稳定逻辑标识，如 "arch-constitution" / "refund-sop"
    version: int = field(default=1)                      # 同一 slug 内单调递增
    title: str = field()                                 # 文档中文标题
    doc_kind: str = field(default="policy", index=True)  # "policy" | "sop" | "playbook" | "reference" | "faq"
    summary: str = field(default="")                     # <= 400 字精炼摘要（供上岗手册首屏投喂）
    content_md: str = field(default="")                  # Markdown 正文（超大文件/附图挂 attachments）
    attachments: list[AttachmentRef] = field(default_factory=list)
    audience_roles: list[str] = field(default_factory=list)  # 可见岗位列表；支持 "*" 或 "__public__"
    rls_scope: dict[str, str] = field(default_factory=dict)  # 区域/视角/业务线隔离标签
    mandatory_on_dock: bool = field(default=False)       # 上岗（get_role_handbook）时是否强制首屏摘要注入
    linked_entities: list[str] = field(default_factory=list) # 关联的结构化实体名（用于反腐烂追踪）
    derived_from_case_ids: list[str] = field(default_factory=list)  # 由哪些情景判例巩固而来
    supersedes_doc_id: str = field(default="")           # 替代的上一版本 doc_id
    owner_role: str = field(default="")                  # 维护责任岗位
    review_by_at: datetime | None = field(default=None)  # 下次反腐烂复核截止时间
    status: str = field(default="DRAFT", index=True)
    published_by: str = field(default="")
    published_at: datetime | None = field(default=None)
    created_at: datetime = field(default_factory=...)
```

**与代码级 `@sop` 的精确分工（绝不冲突、零双真源歧义）**：
- 代码里的 `@sop` = **出厂最小不变量规程**（随领域蓝图版本固化，确保新世界冷启动即具备基本行为边界）；
- `KnowledgeDoc(doc_kind="sop" | "playbook")` = **企业运行态生长出来的活态规范手册**（可由授权主管/审计员在不改代码、不重启内核的前提下迭代发布、按区域细分、记录审计轨迹）；
- 两者在 `get_role_handbook` 中按确定性顺序拼接呈现：**核心静态 `@sop`（宪法底线） → 本岗必读生效 `KnowledgeDoc`（活态细则） → 可按需查阅目录**。

### 2.2 原语二：`EpisodeCase(Entity)` —— 温层核准情景判例库

企业情景记忆严格划分为**热层（原始轨迹）**与**温层（核准判例）**，避免直接把原始脏日志当经验投喂：

- **热层（Raw Episode Trace，零重复存储）**：
  - 由现有 `CounterChat`（对外/跨世界对话线程）、`WorkItem`（派单/回执/截图 `AttachmentRef`）与 `ontology_ledger`（操作流水）原位承载；
  - 仅用于**同一业务实体在途流转时的上下文续接**（如换客服接管对话、换评委复测）以及事后审计取证。
- **温层（Curated `EpisodeCase`，跨任务可检索复用的组织判例）**：
  - 只有经过提炼、脱敏并由授权岗位标定正反结论的高价值事件，才发布为 `EpisodeCase`：

```python
class EpisodeCase(Entity):
    """内置企业核准情景判例与事故复盘档案（联结主义温层情景记忆）。"""

    __tablename__ = "ontology_episode_cases"
    __state_labels__ = {
        "DRAFT": "复盘草稿",
        "PUBLISHED": "已核准入库",
        "ARCHIVED": "已归档停用",
    }
    __transitions__ = {
        "DRAFT": ("PUBLISHED", "ARCHIVED"),
        "PUBLISHED": ("ARCHIVED",),
        "ARCHIVED": (),
    }

    case_id: str = field(primary_key=True, auto_generate=True, id_prefix="CASE-")
    title: str = field()                                     # 判例/事故复盘标题
    outcome_kind: str = field(default="PRECEDENT", index=True)  # "PRECEDENT" 正面判例 | "ANTI_PATTERN" 反面踩坑 | "OBSERVATION" 边缘观察
    anchor_entity: str = field(default="", index=True)       # 锚定的结构化实体名（如 "AcceptanceCampaign"）
    anchor_id: str = field(default="", index=True)           # 锚定的具体单据主键
    source_kind: str = field(default="")                     # "work_item" | "counter_thread" | "ledger" | "manual"
    source_id: str = field(default="")                       # 原始轨迹索引（供审计追溯）
    context_summary: str = field()                           # 当时面临的具体边界情境
    decision_rationale: str = field()                        # 当时采取的决策与真实依据
    lesson_learned: str = field()                            # 后续同类场景的明确行动指引或避坑警示
    tags: list[str] = field(default_factory=list)            # 结构化检索标签
    attachments: list[AttachmentRef] = field(default_factory=list)  # 关键现场截图/凭证
    audience_roles: list[str] = field(default_factory=list)  # 严格限定可见岗位（严禁默认 "__public__"）
    rls_scope: dict[str, str] = field(default_factory=dict)  # 严格继承原单据的租户/区域隔离边界
    consolidated_doc_ids: list[str] = field(default_factory=list)  # 已巩固吸收到哪些 KnowledgeDoc
    status: str = field(default="DRAFT", index=True)
    approved_by: str = field(default="")
    created_at: datetime = field(default_factory=...)
```

### 2.3 原语三：M0 运行态巩固闭环 vs M1 Builder 本体演进（严格跨层边界）

参考神经科学互补学习系统（Complementary Learning Systems），企业持续学习严格区分 **M0 运行态巩固（改数据库、零停机、企业主管/审计员自主完成）** 与 **M1 设计态符号硬化（改 `domain/*.py` 本体代码、严格归 `Builder` 走研发门禁发版）**，绝不混层：

```mermaid
flowchart TB
    subgraph M0["M0 运行态（正在营业的 WorldInstance · 改数据库数据，零停机）"]
        RAW["1. 热层原始轨迹（Raw Episode Trace）\nCounterChat 对话 · WorkItem 回执与截图 · Ledger 流水\n（在途单据上下文续接与审计）"]
        CASE["2. 温层核准判例（EpisodeCase · PUBLISHED）\n标定 PRECEDENT 正面判例 / ANTI_PATTERN 踩坑反例\n（跨任务按岗/RLS 检索，Few-Shot 判例参考）"]
        DOC["3. 活态规范与手册（KnowledgeDoc · PUBLISHED）\nL1_OPERATIONAL（操作级） / L2_CONSTITUTIONAL（宪法级）\n（记录 derived_from_case_ids，立刻对无状态员工/Agent 生效）"]
        RAW -->|"授权主管/元审计员复盘提炼 + 脱敏核准"| CASE
        CASE -->|"高频判例收敛 -> 修订 SOP / 政策手册"| DOC
    end

    subgraph M1["M1 设计态（造心/造身研发层 · 严格归 Builder 改 domain/*.py 发版）"]
        HARD["4. 符号硬规则（Entity / FSM / @action / @invariant / 自动化门禁）\n仅当软规范拦不住、必须焊死成不可违背红线时跨层升级"]
    end

    DOC -. "提演进需求工单（⛔ M0 严禁直改源码）" .-> HARD
    DOC -. "上岗必读 / 按需查阅（零本地磁盘权限）" .-> WORKER["无状态人类员工 / 临时 AI Agent\n（通过 OSDK / RoleLease 零记忆上岗）"]
    CASE -. "反面警示 / 同类判例" .-> WORKER
```

**以 `9c12a13d` 事件为例的完整映射**：
1. 原始轨迹：会话 `9c12a13d` 未读架构文档即修改了隐私白名单测试断言；
2. 温层判例：沉淀 `EpisodeCase(outcome_kind="ANTI_PATTERN", title="修复工单静默修改既有隐私白名单测试断言风险")`；
3. 活态规范：巩固为 `KnowledgeDoc(slug="m2-fix-protocol", doc_kind="sop", mandatory_on_dock=True)`，自动随 `handbook` 下发给每一个未来新唤醒的修复 Agent；
4. 符号硬化：进一步沉淀为 `multi_perspective_qa` 的 `@invariant(PENDING_ARCH_REVIEW)` 硬门禁。

---

## 3. 按岗渐进式投喂与零磁盘 OSDK / REST / MCP / 工作台协议

### 3.1 渐进式披露（Progressive Disclosure）与上下文预算

严禁将企业全部文档一次性灌入 Prompt。所有无状态执行单元（人类工作台、内置 `RoleRunner`、外部 `RoleLease` Agent）通过统一的**两层渐进协议**获取企业非结构化记忆：

```python
@dataclass(frozen=True)
class MemoryBudgetPolicy:
    max_mandatory_docs: int = 6              # 上岗手册最多内联必读文档数
    max_mandatory_chars_per_doc: int = 1200  # 单篇内联摘要/正文上限（超长自动截断并提示调用 read_memory_doc）
    max_mandatory_total_chars: int = 4800    # 上岗手册非结构化记忆总字符硬天花板
    max_index_entries: int = 40              # 可查阅目录最大条目数
    max_caution_cases: int = 3               # 上岗手册附带的近期 ANTI_PATTERN 反面警示条数
    max_read_doc_chars: int = 24000          # 单次 read_memory_doc 返回正文上限（超长支持分段 offset/limit）
```

1. **第 1 层 · 上岗自动注入（扩展 `get_role_handbook` / `GET /osdk/handbook`）**：
   - 在现有 `handbook` 返回体中新增 `institutional_memory` 区块（向后兼容，无文档的世界返回空数组，零额外 token）：
     ```json
     {
       "institutional_memory": {
         "mandatory_docs": [
           {
             "doc_id": "DOC-001",
             "slug": "arch-constitution",
             "version": 3,
             "title": "OpenOntology v4 七条架构宪法与分层边界",
             "doc_kind": "policy",
             "summary": "...",
             "content_excerpt": "...",
             "truncated": true,
             "stale_warning": false
           }
         ],
         "available_docs_index": [
           {"doc_id": "DOC-002", "slug": "m2-ui-oracles", "version": 1, "title": "双端打包与硬预言机规程", "doc_kind": "sop", "stale_warning": false}
         ],
         "caution_cases": [
           {"case_id": "CASE-004", "title": "严禁未经架构复核放宽隐私白名单断言", "outcome_kind": "ANTI_PATTERN", "lesson_learned": "..."}
         ]
       }
     }
     ```
2. **第 2 层 · 按需查阅与检索（OSDK + REST + MCP 统一受控只读接口）**：
   - **OSDK 方法**（`osdk.memory.*`）与 **HTTP 端点**（`openontology.serve` 挂于 `/osdk/memory/*`，持 `RoleLease` Bearer 令牌直调，**零宿主机磁盘权限**）：
     - `list_memory_docs(doc_kind?, query?, include_stale=False, limit=20)` → `POST /osdk/memory/list_docs`
     - `read_memory_doc(doc_id_or_slug, offset=0, limit=24000)` → `POST /osdk/memory/read_doc`（按 `slug` 读取时自动返回唯一 `PUBLISHED` 版本；同时支持按 `doc_id` 查阅历史归档版本供审计）
     - `search_episode_cases(query?, outcome_kind?, anchor_entity?, tag?, limit=10)` → `POST /osdk/memory/search_cases`
     - `read_episode_case(case_id)` → `POST /osdk/memory/read_case`
   - **检索实现分层（离线零依赖优先）**：
     - **默认内置引擎**：纯 SQLite 词法 + 字段过滤（`doc_kind` / `tags` / `anchor_entity`）+ SQLite FTS5（回退 `LIKE`）确定性检索，100% 离线、零外部向量库依赖、单元测试完全可复现；
     - **可选扩展协议（`MemoryRetrieverAdapter`）**：运行态支持按需挂载混合向量检索器，但必须遵守 **Pre-Filter 铁律**（见第 4 节不变量 M2），先由内核按 `Actor + Role + RLS + status="PUBLISHED"` 生成允许的主键集合，再仅在白名单集合内排序召回。

### 3.2 写入、修订与审批治理动作（全走 ACID 事务与不可变 `Ledger`）

所有非结构化记忆的写入与状态迁移均作为标准内置动作执行，**严禁旁路直写表**：
- `KnowledgeDoc.create_draft` / `KnowledgeDoc.update_draft` / `KnowledgeDoc.publish` / `KnowledgeDoc.supersede`
- `EpisodeCase.create_draft` / `EpisodeCase.publish` / `EpisodeCase.archive`
- **最小权限默认策略**：普通岗位和外部 `RoleLease` Agent 默认对上述写动作**零权限**；只有在领域模型中显式授予对应动作的岗位（如主管、架构官、元审计员）才可发布/废止，或在明确授权 `create_draft` 时允许一线岗位提交复盘草稿、交由独立审批岗位 `publish`。

### 3.3 双端工作台 UI 投影（Antigravity × DSH 同源，零噪音增量）

- 复用现有顶部 `? 岗位指引` 抽屉，将其扩展为三个清晰页签：**「岗位规程（@sop + 必读规范）」「企业规范库」「历史判例」**，不破坏既有首屏布局与 1440px/440px/360px 视觉硬预言机；
- 过期未复核文档（`review_by_at < now`）在标题旁显示克制的琥珀色徽标「待复核」；
- 拥有发布权限的岗位可在抽屉内新建/编辑草稿并一键发布新版本（自动生成版本链并归档旧版）；
- 公开访客界面（`surface="public"`）仅可浏览 `audience_roles` 显式包含 `"__public__"` 且 `status == "PUBLISHED"` 的公开常见问题（`doc_kind == "faq"`），**物理屏蔽所有内部规范与情景判例**。

---

## 4. 安全、隔离与反腐烂硬不变量（M1–M8）

| 编号 | 不变量名称 | 硬性约束与内核强制位置 |
| :--- | :--- | :--- |
| **M1** | **单生效版原子切换** | 同一 `slug` 在任意时刻最多只能存在 **1 份** `status == "PUBLISHED"` 的 `KnowledgeDoc`；调用 `publish` 时在同 ACID 事务内自动将旧 `PUBLISHED` 版本迁移至 `SUPERSEDED` 并写入 `supersedes_doc_id` 与 `Ledger`。 |
| **M2** | **Pre-Filter 权限与 RLS 隔离** | 所有 `handbook` / `list` / `read` / `search` 均先通过 `enforce_runtime_caller_access`（含权威 CRL 零窗口校验），再硬过滤 `actor.role in audience_roles`（或 `"*"`）与 `rls_scope_matches`；任何可选语义检索器严禁越过 Pre-Filter 集合，杜绝跨区/跨视角/跨租户侧信道。 |
| **M3** | **公开边界零内部记忆泄露** | `surface="public"` 与 `__public__` 访客仅允许读取 `audience_roles` 显式含 `"__public__"` 且 `status == "PUBLISHED"` 的 `KnowledgeDoc`；**永不允许向 `__public__` 暴露任何 `EpisodeCase`**（防内部事故与客户沟通隐私泄露）。 |
| **M4** | **执行与发布权分离** | 默认零隐式写权限；外部 `RoleLease` Agent 未显式授权 `publish` 时，即使拥有 `create_draft` 提交复盘建议权，也物理无法将其生效为企业规范或判例，防止幻觉自污染（Self-Poisoning）。 |
| **M5** | **原始轨迹与核准判例物理分层** | `search_episode_cases` 与 `handbook.caution_cases` 永远只读取 `status == "PUBLISHED"` 的 `EpisodeCase`，严禁直接把未甄别的原始对话/失败日志混作判例注入新会话。 |
| **M6** | **上下文预算硬天花板** | `get_role_handbook` 严格受 `MemoryBudgetPolicy` 字符与条数上限约束，超限确定性降级为摘要/目录索引，防止大企业文档撑爆 Agent 上下文。 |
| **M7** | **反腐烂可见性（Anti-Rot）** | `review_by_at` 过期后自动标记 `stale_warning=True` 并在工作台与审计查询中显式提示，避免文档悄无声息腐烂；同时默认不阻断日常业务运转。 |
| **M8** | **沙盘隔离与零行业硬编码** | `sandbox` 内修订的文档与判例仅落沙盘库、绝不污染 `live` 库，`reset_sandbox` 完整回滚；内核代码 100% 领域无关，全通过 Gate 1–6。 |

---

## 5. 模块规划与分期实施路线（待 `oo-team` 本轮收敛后启动）

| 阶段 | 交付模块与范围 | 验证门禁 |
| :--- | :--- | :--- |
| **Phase 1 · 内核数据模型与受控 OSDK/REST** | 新增纯 PIM [openontology/memory.py](../../openontology/memory.py)（`KnowledgeDoc`、`EpisodeCase`、单生效版不变量）；新增 [openontology/runtime/memory_store.py](../../openontology/runtime/memory_store.py)（Pre-Filter 权限膜、FTS5/词法检索、`MemoryBudgetPolicy`、发布原子替换）；扩展 `osdk.py`、`serve.py`（`/osdk/memory/*`）与 `get_role_handbook`。 | 新增 `tests/test_rfc0014_dual_memory.py`（正反向单测 + 越权/RLS/公开边界/自污染/预算截断/沙盘隔离全对抗覆盖）+ Gate 1–6 全绿。 |
| **Phase 2 · 无磁盘外部 Agent 自举验真** | 升级 `examples/multi_perspective_qa` 与 `antigravity_a2a_bridge.py`：将 `docs/architecture.md` 核心章节与典型 `ANTI_PATTERN` 判例装入世界内置 `KnowledgeDoc` / `EpisodeCase`；验证**零本地路径引用**的外部 `RoleLease` 修复 Agent 仅凭 `/osdk/handbook` + `/osdk/memory/read_doc` 即可获取完整架构边界与避坑判例。 | `examples/multi_perspective_qa/tests/` 全绿 + `check_pim_gates` + `verify_wiring` + `verify_differential_falsification`。 |
| **Phase 3 · 双端工作台 UI 投影** | 在 `plugins/antigravity-openontology/ui/src/` 拆出独立 `memory_drawer.js` 挂载至 `? 岗位指引` 抽屉（规范阅读、历史判例、待复核黄灯、授权岗位草稿/发布），同步打包 Antigravity `m0_cards_app.html` 与 DSH `client.js`。 | 双端 JS 单测 + `scripts/verify_m2_ui_oracles.py` + 移交 `oo-team` 跑一轮黑盒多视角验收直至 `SIGN_OFF`。 |
| **Phase 4 · 可选语义检索适配接口（按需）** | 暴露 `MemoryRetrieverAdapter` 协议，支持超大型企业接入本地/云端混合向量召回，内核强制执行 Pre-Filter 白名单集合约束。 | 侧信道对抗测试（验证未授权高相似度文档 0 召回、0 评分泄露）。 |

---

## 6. 待确认设计决议（开工前最终对齐）

在 `oo-team` 完成本轮验收、正式进入 Phase 1 编码前，请确认以下 3 项默认决议（不反对即按推荐方案落地）：

1. **决议 A · 内置实体挂载方式**：将 `KnowledgeDoc` 与 `EpisodeCase` 像 `WorkItem` / `WorkItemGroup` 一样作为内核默认内置实体（所有 `WorldInstance` 开箱即用，未写入文档时零提示词开销、零 UI 干扰）。**（推荐）**
2. **决议 B · 一线岗位的复盘草稿权**：严格遵循最小权限原则——所有岗位默认零记忆写权限；是否允许一线岗位（或外部 Agent）提 `EpisodeCase` 草稿，由具体本体在 `Role.allowed_actions` 中显式授予 `EpisodeCase.create_draft`，发布权（`publish`）独立授权给主管/审计员。**（推荐）**
3. **决议 C · 文档过期（`review_by_at`）处理策略**：默认采取**黄灯告警（`stale_warning=True`）**而非硬阻断业务（Hard Fail），兼顾反腐烂可见性与生产高可用；高合规本体可自行叠加 `@invariant` 升级为硬阻断。**（推荐）**
