# RFC-0004：PIM 业务纯洁性归位、受控语义原型与中大型本体认知分治设计

> **状态**：设计草案（待评审拍板）  
> **适用版本**：OpenOntology v4（M2 内核、PSM 运行态、Mermaid 蓝图与 M0 四卡片协议）  
> **前置文档**：[architecture.md](file:///Users/guci/work/openontology_v2/docs/architecture.md)、[rfc_m2_v4_clean_metamodel.md](file:///Users/guci/work/openontology_v2/docs/rfcs/rfc_0002_v4_clean_metamodel.md)、[rfc_m0_dsh_card_protocol.md](file:///Users/guci/work/openontology_v2/docs/rfcs/rfc_0003_m0_card_protocol.md)、[correctness_assurance_methodology.md](file:///Users/guci/work/openontology_v2/docs/principles/correctness_assurance_methodology.md)

---

## 1. 背景与问题诊断

当 OpenOntology v4 从小型单域本体（3~8 个实体，如园区报修、装备融资租赁）迈向中大型企业一体机本体（15+ 实体，如 `huaxia_erp` 进销存财务一体化）时，暴露出两个相互纠缠、但本质不同的深层架构问题：

### 1.1 问题一：PSM（身体）同步技术污染倒灌进 PIM（心灵）

以 [huaxia_erp_domain.py](file:///Users/guci/work/openontology_v2/examples/huaxia_erp/domain/huaxia_erp_domain.py) 为实证样本，纯 PIM 领域模型里出现了大量与业务本质无关的遗留 ERP 同步胶水：

1. **实体被塞满技术同步字段**：4 个主数据实体携带 `external_id`；6 张核心交易单据全部携带 `external_doc_no`、`sync_status`、`sync_revision`（共 **22 个纯技术字段**）。
2. **领域动作被同步回调与双胞胎动作淹没**：6 张单据各复制了 `record_external_doc_no()` 与 `mark_external_unaudited()`（**12 个纯技术动作**）；为迎合现有 [BidirectionalSyncAdapter](file:///Users/guci/work/openontology_v2/openontology/runtime/adapters.py#L364-L646) 的 `uplink_action` 参数，又额外造出 5 个 `upsert_*_from_external`（**合计 17 个技术动作节点**）。
3. **业务方法与旧 IT 设施硬耦合**：`PurchaseOrder.submit()`、`unaudit()` 等核心业务方法内直接写死 `_emit_purchase_order_push` / `_emit_document_unaudit` 及 `sync_revision += 1`。若企业未来下线旧 ERP、独立运行 OpenOntology，或将旧 ERP 从华夏换成金蝶/用友，纯 PIM 业务蓝图本应**零改动**，当前却被迫大改。
4. **制度性诱因在 M2 与手册**：现行 [user_manual.md](file:///Users/guci/work/openontology_v2/docs/user_manual.md#L502-L566) 直接示范 `PurchaseOrder.record_erp_po_number` 与 `sync_supplier_from_erp`；PSM 层的 `CrosswalkTable` 与 `ontology_outbox` 虽然已存储外部单号与同步状态，却不支持“事务内订阅业务状态变迁自动写 Outbox 并静默回绑 Crosswalk”，倒逼建模师把整套同步状态机倒灌回 PIM，进而把底层技术细节暴露给了业务蓝图与一线操作员。

### 1.2 问题二：中大型本体的文件膨胀与业务协同图认知过载

以 `huaxia_erp` 全景文档为例：

- **代码与类图膨胀**：`huaxia_erp_domain.py` 单文件达到 **201 KB（~4,100 行）**；17 类实体 + 30+ 外键关系平铺在一张 `classDiagram` 中，超出人类单屏工作记忆（7±2 组块）。
- **业务协同图严重过载（8 条泳道、80+ 节点、210 条连线）**：拆解 [dsl_mermaid.py](file:///Users/guci/work/openontology_v2/openontology/dsl_mermaid.py#L652-L1032) 的投影逻辑，约 **75%** 的视觉噪音来自四类根因：
  1. **主数据 `require` 笛卡尔积爆炸（`dsl_mermaid.py:812-822`）**：4 类主数据的 8 个建档/同步动作向 10+ 交易制单动作轰出 **75+ 条**无流程意义的外键参照连线（“登记商品 → 创建销售出库单”是静态 ER 关系，不是动态流程流转）。
  2. **技术同步泳道噪音**：上述 17 个回写/同步节点塞满 `LANE_CORE_FLOW`，额外制造 40+ 条虚线。
  3. **主数据 CRUD 混入交易主干**：4 类主数据的 `启用 ↔ 停用 → 归档`（16 节点 + 32 边）与采销存财交易搅在一起。
  4. **重复终态圆圈与局部回环**：12 个分散的 `结束 已作废 / 已归档 / 已强制结单` 圆圈把主干流拉成毛线团。

---

## 2. 架构宪法与设计边界

在引入任何新概念前，本 RFC 明确四条不可突破的架构红线：

### 红线 1：PSM 透明原则（对 PIM 与业务人员 100% 隐形）——主数据同一性与数据主权的前提

本条款与 [architecture.md §1 宪法第 6 条](file:///Users/guci/work/openontology_v2/docs/architecture.md#L29-L33) 严格对齐：**PSM（身体）对纯 PIM（心灵）及日常 M0 业务操作员必须保持完全透明，就像开车不看曲轴转速、聊天不看 CPU/内存。**

| 类别 | 典型例子 | 归属层次 | 对一线业务员可见性 |
| :--- | :--- | :--- | :--- |
| **业务世界外部参与者与商业凭证** | 银行打款网关、物流承运商、税务开票、外聘审批主管；快递运单号、发票号、银行回单号 | **PIM（`domain/`）** 声明 `ServiceInterface` / `AgentInterface` 或实体业务字段 | **完全可见**（业务员亲手拍板的商业行为，预演与详情卡正常展示） |
| **遗留 IT 镜像 / 底层同步基础设施** | 同步单据到老华夏 ERP / SAP、拉取老 ERP 基础表、老 ERP 影子单号（如 `CGDD...`）、同步版本号、同步状态 | **PSM（`runtime/`）** 声明式同步绑定 + `Crosswalk` + `Outbox` | **100% 透明不可见**（仅在 FDE 诊断/波普尔对账工具与不可自愈 `DEAD_LETTER` 运维故障灯中可见） |

**为什么 PSM 透明是不可妥协的战略底线**：
1. **未来主数据同一性算法（Master Data Entity Resolution）的前提**：同一真实客户/商品在 ERP、CRM、WMS、飞书中往往存在多套异构主键与合并历史；只有 PIM 实体保持唯一纯净身份且业务员零感知外部主键，PSM 才能在底层动态合并、消歧与重绑多源 `Crosswalk`，而不撕裂任何上层业务规则与界面。
2. **未来数据主权（Data Sovereignty）平滑迁移的前提**：只有当蓝图与 M0 工作台完全不暴露底层主副本位置与老系统同步状态时，企业才能在业务员零感知的前提下将主数据与交易主权从“依附遗留 ERP”平滑迁至“OpenOntology 自主掌控（老系统退化或下线）”或迁移至私有/加密/联邦存储。

### 红线 2：拒绝「重型上位本体继承树」，采用「受控闭合语义原型（精简版 UML Profile 哲学）」

- **为什么拒绝重型上位本体继承（如 `BaseEnterpriseDocument` / `BaseMasterData`）**：
  1. **违背 M2 语言学中立性**：M2 如汉语/英语，不预设某一行业的物理陈述（[correctness_assurance_methodology.md](file:///Users/guci/work/openontology_v2/docs/principles/correctness_assurance_methodology.md)）。把进销存的“审核/反审核/含税金额”写死进上位基类，遇到园区报修、医疗批签发、科研实验流立刻水土不服。
  2. **继承复杂性失控**：上位基类无法预知子本体的岗位名（`roles`）与状态机形态，还会引入 SQLAlchemy 多态映射与 `@invariant` 覆写冲突。
  3. **范畴错位**：“主数据/单据/台账”是实体语义分类，“价值流”是跨岗位跨单据的动态拓扑，不属于同一继承树。
- **为什么借鉴 UML Profile 的“骨”而拒绝它的“皮”**：
  - 学其“骨”：像已有的 `masked=True`、`rls_tag=True`、`Ref.where(...)` 一样，以**零字段侵入、零继承耦合的极简元数据注解**附着在纯正 M2 一等公民上；
  - 拒其“皮”：绝不开放无限自定义 Stereotype 的重型元元编程引擎。**M2 准入铁律**：一个语义标签只有在能确定性驱动「蓝图投影 / M0 卡片 / 门禁 / 证伪器 / PSM 同步」中**至少两个核心子系统**时，才允许进入 M2 闭合枚举；行业复用模板（如“中国进销存单头明细一致红线工厂”）下沉至 **M1.5 纯 Python 组合库**，M2 内核对其保持 100% 无知。

### 红线 3：静态竖切（`Module`）与动态横切（`Flow`）正交解耦

- 静态模块（采购、销售、仓储、财务）是**竖向职能分治**，解决大文件拆分、类图分片与工作台分组；
- 业务协同（如“以销定购”横跨 `销售 → 采购 → 仓储 → 财务`）是**横向端到端价值流**，绝不能简单按静态 `Module` 切碎协同图。

### 红线 4：三档规模演进标尺

| 本体规模 | 推荐组织方式 | 事务与 `@invariant` 边界 |
| :--- | :--- | :--- |
| **小型（≤ 8 实体）** | 单文件 `domain/` + 自动降噪协同图（零额外注解，100% 向后兼容） | 单 `Ontology` 单库单事务 |
| **中大型单体（10 ~ 40 实体）** | 同一 `Ontology` 内启用 `kind` 原型 + `onto.module(...)` 多文件拆分 + L1/L2 价值流切片 | 仍保持单 `Ontology` 单库单事务，跨模块 `Ref[T]` 与全局 `@invariant` 强一致 |
| **超大型多系统（> 40 实体 / 跨团队自治）** | 拆分为多个独立 `Ontology`，经既有 `ServiceInterface`（OpenAPI/Outbox/`@webhook`）与 `AgentInterface`（A2A `WorkItem`）松耦合协作 | 跨本体最终一致，不把 `module` 复杂化成半吊子分布式事务 |

---

## 3. 总体架构全景：四大正交支柱

```mermaid
flowchart TB
    subgraph PIM["设计心灵 · 纯 PIM（domain/，零同步胶水）"]
        K["支柱二 A：闭合实体原型<br/>@onto.entity(kind='master'|'document'|'ledger')"]
        M["支柱二 B：静态逻辑模块<br/>onto.module('procurement', ...) 多文件挂载"]
        F["支柱三：动态价值流视角<br/>自动连通主链切片 + 可选 @onto.flow(...)"]
    end

    subgraph PSM["设计身体 · PSM 运行态（runtime/，对业务员 100% 透明隐形）"]
        SR["支柱一 A：事务内状态变迁订阅<br/>runtime.bind_sync_rule(SyncRule)"]
        CW["支柱一 B：Crosswalk + Outbox 自动回绑<br/>ontology_sync_links / adapters.sqlite3"]
        UP["支柱一 C：无双胞胎上行同步<br/>BidirectionalSyncAdapter 复用纯业务动作"]
    end

    subgraph PROJ["确定性下游消费者（自动受益）"]
        MM["Mermaid 蓝图引擎<br/>L1 鸟瞰 + L2 价值流泳道 + 分模块类图"]
        UI["M0 四卡片工作台<br/>纯业务分组导航（零 PSM 同步噪音）"]
        GATE["FDE 运维诊断 & 波普尔证伪<br/>语义污染告警 + ledger 优先对账 + Crosswalk 对齐"]
    end

    K --> MM & UI & GATE
    M --> MM & UI
    F --> MM
    SR --> CW --> GATE
    UP --> CW
```

---

## 4. 支柱一：PSM 声明式事务同步与透明隔离（彻底清除 PIM 与 M0 业务层的同步污染）

### 4.1 事务内原子挂接点（复用现有 `SAVEPOINT` 机制）

当前 [engine.py](file:///Users/guci/work/openontology_v2/openontology/runtime/engine.py#L1098-L1195) 的写事务主链路具备天然完美的挂接窗口：

```mermaid
sequenceDiagram
    participant Act as 业务动作 (@action / @op)
    participant Eng as OntologyRuntime (SAVEPOINT)
    participant Inv as 全局 @invariant
    participant Sync as PSM SyncRule 评估器（静默基础设施层）
    participant Out as ontology_outbox + Crosswalk
    participant Ext as 外部 ERP 适配器 / 沙盘熔断器

    Act->>Eng: 纯业务变更（无任何同步代码）
    Eng->>Eng: tracker.finalize() 产出 EntityDiff + FSM 校验
    Eng->>Inv: 全量 @invariant 校验通过
    Eng->>Sync: 仅当存在注册的 SyncRule：按 diffs + 只读上下文评估匹配规则
    Sync->>Out: 同一 SAVEPOINT 内原子写入静默基础设施 Outbox（origin='psm_sync'）
    Eng->>Eng: compute_diff_hash(diffs, staged_outbox)
    alt dry_run == True
        Eng-->>Act: SAVEPOINT 回滚；业务员预演卡仅展示纯业务 Diff 与商业承诺（静默屏蔽 psm_sync）
    else 正式提交
        Eng->>Eng: SAVEPOINT & DB 事务提交（业务变更与 Outbox 严格同生共死）
        Eng->>Ext: Post-Commit 后台静默投递（沙盘态自动经 SandboxAdapterGuard 熔断）
        Ext-->>Out: 返回外部单号 -> 自动写入 Crosswalk（零 PIM 回调，对业务员完全透明！）
    end
```

**这一挂接点的五重零成本红利**：
1. **严格原子性**：业务状态推进与外部同步 Outbox 在同一个数据库 `SAVEPOINT` 内提交或回滚，绝无“单据审核了但漏推 ERP”的双写裂缝。
2. **业务员预演卡零噪音（商业承诺 vs 静默基础设施分离）**：Outbox 记录区分 `origin="domain_commitment"`（PIM 显式 `tx.emit_service_call` 发起的真实商业承诺，如银行打款）与 `origin="psm_sync"`（PSM 声明式同步规则产生的底层镜像复制）。`dry_run` 预演卡只向业务员展示 `domain_commitment`，对 `psm_sync` 保持静默透明（而在 `dry_run` 结束时 `SAVEPOINT` 照样彻底回滚零副作用）。
3. **TOCTOU 双哈希完整保护**：底层 `raw_diff_hash` 覆盖全部实体变更与外发意图，并发漂移依然被精准拦截。
4. **沙盘熔断静默生效**：投递统一走 `_dispatch_service_outbox` → `SandboxAdapterGuard`，沙盘演练零真实外写，拦截记录供 FDE 审计，而不向业务员弹出技术熔断术语。
5. **波普尔物理证伪与未来主数据同一性直接对齐**：`DifferentialFalsifier` 与 FDE 诊断工具直接通过 PSM `Crosswalk` + `ontology_sync_links` + `ontology_outbox` 验证 `本体实体 ↔ 外部物理表` 的同态一致性，不再依赖实体上硬编码的 `sync_status` 字段；未来引入主数据同一性算法与数据主权切换时，只需在 PSM 层升级映射与路由策略，PIM 与 M0 卡片零改动。

### 4.2 PSM 下行同步规则 API（`openontology.runtime`）

在 `runtime/<biz>_runtime.py` 中声明，对 `domain/` 完全透明：

```python
from openontology.runtime import SyncRule, SyncContext

# 规则 1：采购单进入已审核 -> 自动推送至外部 ERP，成功回执自动绑定 Crosswalk
rt.bind_sync_rule(
    SyncRule(
        rule_id="huaxia_push_po",
        entity="PurchaseOrder",
        on_transition=(("draft", "pending_approval"), ("approved",)),
        target="huaxia_erp_sync",              # PSM 侧注册的外部同步通道（无需在 PIM 声明 ServiceInterface）
        operation="push_purchase_order",
        build_payload=lambda ctx: _build_po_erp_payload(ctx),
        idempotency_key=lambda ctx: f"PO_PUSH:{ctx.entity_id}:r{ctx.sync_revision}",
        extract_external_id=lambda result: str(result.get("external_doc_no") or ""),
        dead_letter_role="OperationsManager",
        description="推送已审核采购订单至华夏 ERP",
    )
)

# 规则 2：采购单从已审核反审核退回草稿 -> 自动查 Crosswalk 拿外部单号并下发撤回指令
rt.bind_sync_rule(
    SyncRule(
        rule_id="huaxia_unaudit_po",
        entity="PurchaseOrder",
        on_transition=(("approved",), ("draft",)),
        when=lambda ctx: bool(ctx.external_id),  # 未曾同步到外部系统则静默跳过
        target="huaxia_erp_sync",
        operation="unaudit_purchase_order",
        build_payload=lambda ctx: {"doc_id": ctx.entity_id, "external_doc_no": ctx.external_id},
        idempotency_key=lambda ctx: f"PO_UNAUDIT:{ctx.entity_id}:r{ctx.sync_revision}",
        on_acknowledged="mark_unsynced",       # 保留 Crosswalk 映射供重审复用，但将同步态标为未同步
        dead_letter_role="OperationsManager",
        description="撤回华夏 ERP 已审核采购订单",
    )
)
```

**关键设计细节**：
- **`SyncContext`（严格只读）**：暴露 `entity_type`、`entity_id`、`diff`（`before`/`after`）、`read_tx`（只读 `ReadContext`，可查关联明细行与往来单位）、`external_id`（PSM `Crosswalk` 当前映射，无则为 `None`）、`sync_revision`（由 PSM 同步链接表自动递增，不污染 PIM 实体）、`actor`、`now`。
- **同步通道与 PIM `ServiceInterface` 解耦**：`runtime.bind_sync_channel("huaxia_erp_sync", adapter)` 允许挂载纯 PSM 级外部同步适配器，无需在 PIM 中伪造一个 `ExternalErpGateway(ServiceInterface)`。同时兼容已有的 PIM `ServiceInterface` 适配器。
- **持久化同步链接表（PSM 托管，不进 PIM 元模型）**：在运行时持久化层维护 `ontology_sync_links(target, entity_type, entity_id, external_id, sync_status, sync_revision, last_call_id, last_error, updated_at)`，并与 `CrosswalkTable` 双向同步：
  - `sync_status` 枚举由内核统一管理：`NOT_SYNCED` / `PENDING_SYNC` / `SYNCED` / `PENDING_REVERT` / `FAILED` / `DEAD_LETTER` / `SANDBOX_INTERCEPTED`；
  - `ontology_outbox` 增加轻量可选追溯列 `source_entity_type`、`source_entity_id`、`sync_rule_id`，使单据与发件箱 100% 可回溯。
- **沙盘与只读安全**：在 `dry_run` 中绝不改动 `ontology_sync_links`；沙盘模式下 `ontology_sync_links` 随 `brain.sqlite3` 一起被隔离快照，且外发经 `SandboxAdapterGuard` 熔断后自动标记为 `SANDBOX_INTERCEPTED`。

### 4.3 PSM 上行主数据同步：消除 `upsert_*_from_external` 双胞胎动作

升级 `BidirectionalSyncAdapter` 支持两种纯净上行模式（完全向后兼容原有 `uplink_action`）：

1. **模式 A（推荐 · 复用纯业务新建/更新动作）**：
   ```python
   BidirectionalSyncAdapter(
       ...,
       create_action="OperationsService.register_product",
       update_action="Product.update_master_profile",   # 均是人类岗位本来就用的纯业务动作
       actor=Actor(actor_id="sync:huaxia_erp", role="OperationsManager", ...),
   )
   ```
   当 `Crosswalk` 未命中且 Brain 中尚无该主键时调 `create_action`，已存在时按最小变更 `delta` 调 `update_action`，无需在 PIM 另写 `upsert_product_from_external`。
2. **模式 B（单动作幂等写入）**：若业务本身就提供一个纯业务 `register_or_update_product`（人类与同步源共用），直接传 `uplink_action="OperationsService.register_or_update_product"`。

### 4.4 FDE 运维诊断与故障灯机制（严格遵守 PSM 透明原则）

严格贯彻 [architecture.md 宪法第 6 条](file:///Users/guci/work/openontology_v2/docs/architecture.md#L29-L33)：

1. **M0 四卡片零改造、零技术暴露**：RFC-0003（`Entity` / `Service` / `Role` / `Mailbox`）**不新增**任何外部同步角标字段。一线业务员打开 `PO-2026-001` 只看到纯粹的业务信息（供应商、金额、单据状态、明细行）；原有面向遗留 `sync_status` 字段的沙盘提示兼容逻辑可在存量本体完成净化后逐步退役。
2. **仅向 FDE / IT 运维暴露诊断工具（开盖修车）**：在 `openontology_fde` 中提供只读诊断入口（如 `inspect_sync_links` / `verify_differential_falsification`），供 AI-FDE 与 IT 运维核查 `Crosswalk` 主键映射、`ontology_sync_links` 同步状态、`ontology_outbox` 积压与 `sandbox_intercepts`（所有返回体严格经过脱敏清洗）。
3. **仅在不可自愈死信时亮起“故障灯”**：后台瞬时网络抖动（503/超时）由 Outbox 静默指数退避重试自愈，业务员全程无感；只有当重试彻底耗尽进入 `DEAD_LETTER` 时，才向配置的运维/管理员通道（`dead_letter_role`）派发一条脱敏后的系统同步异常待办，通知 IT 人员介入排障与重放。

### 4.5 PIM 语义纯洁性门禁（Gate 3 软告警）

在 [dsl.py](file:///Users/guci/work/openontology_v2/openontology/dsl.py) `check_pim_gates` 中新增非阻塞提示 `Gate3_PIM_Sync_Pollution_Advisory`（`warnings` 级，绝不破坏旧本体通过率）：
- 当检测到实体字段名命中 `external_doc_no` / `external_id` / `sync_status` / `sync_revision` / `erp_sync_*`，或动作名命中 `record_external_*` / `mark_external_*` / `upsert_*_from_external` / `sync_*_from_erp` 时，给出明确中文架构建议：*“检测到疑似遗留系统同步技术字段/动作，建议移至 PSM `runtime/` 使用 `bind_sync_rule` 与 `Crosswalk` 托管，保持业务蓝图纯洁。”*

---

## 5. 支柱二：闭合实体语义原型（`kind`）与静态分治（`onto.module`）

### 5.1 闭合实体语义原型：`@onto.entity(kind=...)`

M2 仅开放一个极薄、闭合的语义原型参数（默认 `kind=None`，100% 向后兼容）：

```python
EntityKind = Literal["master", "document", "ledger"]

@onto.entity(kind="master")
class Product(Entity):
    """商品档案"""
    ...

@onto.entity(kind="document")
class PurchaseOrder(Entity):
    """采购订单"""
    ...

@onto.entity(kind="ledger")
class WarehouseStock(Entity):
    """分仓库存台账"""
    ...
```

> 注：内置基类 `WorkItem`（及其子类）已天然代表第 4 类「协作待办」，无需重复标注 `kind`；单据明细子行（如 `PurchaseOrderLine`）若未标注，自动归属其父 `document`（或标为 `kind="document"`，通过指向主单的 `Ref` 自动识别为从表行）。

#### 单个 `kind` 标签同时驱动四大 M2 子系统

| 消费者子系统 | `master`（主数据档案） | `document`（业务单据/事务） | `ledger`（余额/台账/资源池） |
| :--- | :--- | :--- | :--- |
| **Mermaid 协同图** | 不向单据画 `tx.require` 边；启停维护归入「主数据治理」子图 | **核心主干节点**；构建跨岗端到端价值流 | 不作为流程步骤节点；仅在影响它的单据旁标动账提示 |
| **M0 四卡片工作台** | 实体快查自动归入「基础档案」区 | 实体快查置顶归入「业务单据」区 | 实体快查归入「台账余额」区，突出溯源单据子表 |
| **PIM 静态门禁** | 常规校验 | 常规 FSM 活性与可达性校验 | 若存在无 `@invariant` 守卫的直接写动作，发风险提醒 |
| **波普尔差分证伪** | 侧重主数据完整性与脱敏校验 | 侧重 FSM 边与外部单据 `ΔS_ext` | **自动标为总账/余额双世界对账重点标的** |

#### 未显式标注时的零破坏兜底推断（`infer_entity_kind`）

对于未填写 `kind` 的存量旧本体（如 `facility`、`o2c`、`equip_lease`），投影层提供纯确定性的只读推断（**显式声明永远优先**）：
1. 继承 `WorkItem` → 视为协作待办（不归入三类普通实体）；
2. 无复杂交易 FSM 且被 ≥2 个实体通过 `Ref` 指向、或状态机仅由启停/归档词集（`active` / `disabled` / `inactive` / `suspended` / `archived` / `discontinued`）构成 → 推断为 `master`；
3. 无自身 FSM 且被多个交易动作修改数值字段（或被 `@invariant` 校验非负/上限）→ 推断为 `ledger`；
4. 其余含多态生命周期的业务对象 → 推断为 `document`。

#### 5.1.1 两层正交构造型：主数据语义子类（`archetype`）与满足关系（`satisfies`）

顶层 `kind`（`master` / `document` / `ledger`）面向前端工作台折叠、蓝图分层与状态机门禁，**永久保持极简 3 类**，避免给一线业务用户与领域建模师增加认知负担。

但在跨企业集成、主数据同一性算法与 REA 价值交换中，主数据（`kind="master"`）内部存在本质的本体论分界——**具体个体（有严格时空/法律同一性）** 与 **抽象理念/规格（无物理个体同一性，跨企业仅存在家族相似与规格蕴含）** 绝不可混为一谈。因此，M2 在 `master` 之下引入第二层完全可选、向后兼容的正交构造型 **`archetype`** 与显式满足关系 **`satisfies`**：

```python
MasterArchetype = Literal["party", "spec", "asset", "policy"]

@mod_catalog.entity(kind="master", archetype="party")
class BusinessParty(Entity): ...          # 制度主体：权威同一性（信用代码/证件号）

@mod_catalog.entity(kind="master", archetype="spec")
class CatalogItem(Entity): ...            # 理念/品目（REA ResourceType）：家族相似 + 规格谓词

@mod_catalog.entity(kind="master", archetype="asset", satisfies=CatalogItem)
class SerializedDevice(Entity): ...       # 单件物理实体（REA EconomicResource）：物理同一性，满足 spec

@mod_inv.entity(kind="ledger", satisfies=CatalogItem)
class SiteStockBalance(Entity): ...       # 同质批次/分仓库存物理载体：按库位+数量满足 spec
```

| 主数据语义子类（`archetype`） | 本体论本质与 REA 对应 | 跨世界对齐策略（`alignment_strategy`） | 典型企业对象 |
| :--- | :--- | :--- | :--- |
| **`party`**（制度主体） | 社会/法律建构的自治个体（REA `Agent`） | **`authoritative_identity`**（权威公共编码精确同一） | 法人主体、往来公司、自然人员工、部门、银行/监管机构 |
| **`spec`**（理念 / 品目） | 抽象类型/规格条件（REA `ResourceType`） | **`family_resemblance`**（语义向量家族相似 + 属性谓词排异） | 商品 SKU、物料规格、服务品目、工艺配方 BOM、岗位定编 |
| **`asset`**（物理实体 / 载体） | 具时空唯一性的物理个体（REA `EconomicResource`） | **`physical_identity`**（序列号/车架号/物理坐标准确同一） | 序列化仪器设备、车辆、房产、仓库场地、特定机台 |
| **`policy`**（规则与标准） | 制度条款、费率与版本化约束 | **`versioned_rule`**（生效区间与版本口径对齐） | 会计期间、用工合同标准、价目表、质检国标、股权名册 |

**三条核心设计边界（防止过度哲学化踩坑）**：
1. **承诺/计划层 vs 履约/事件层（而非按部门一刀切）**：销售/采购/BOM **大多**指向 `spec`（买 100 台某型号手机、按配方计划领料），但在二手房/唯一设备/特定机台预约场景下也可直接指向唯一 `asset`；真正从 `spec` 向 `asset`（或同质批次 `ledger`）坍塌的时刻发生在**拣货分配、序列号绑定、发运交割与完工入库**等物理履约节点。
2. **单件实体与同质批次双轨覆盖**：`satisfies` 既可声明在单件物理实体（`kind="master", archetype="asset"`）上，也可声明在同质批次/库存台账载体（`kind="ledger"`）上，且支持一对多（同一物理个体可同时满足多个规格理念，或随质检降级切换所满足的理念）。
3. **编译期护栏**：仅 `kind="master"` 可声明 `archetype`（传 `archetype` 且省略 `kind` 时自动归入 `kind="master"`）；`satisfies` 目标必须在本体中存在且不得自指，若目标显式声明了 `archetype` 则应为 `spec`（由 `check_pim_gates` 的 `Gate_Stereotype_Satisfies_Target` 静默护航）。

### 5.2 静态分治与多文件挂载：`onto.module(...)`

为解决 200 KB 单文件臃肿与 17 实体巨型类图，在 [dsl.py](file:///Users/guci/work/openontology_v2/openontology/dsl.py) 引入极轻量逻辑命名空间 `DomainModule`（对应 UML `Package`，**零运行时数据库拆分、零分布式事务代价**）：

```python
# domain/_onto.py
from openontology import Ontology
huaxia_erp = Ontology("huaxia_erp", description="华夏进销存与财务一体化")

# domain/master_data.py
master = huaxia_erp.module("master_data", label="主数据档案", description="商品、仓库、往来单位与结算账户")

@master.entity(kind="master")
class Product(Entity): ...

# domain/procurement.py
proc = huaxia_erp.module("procurement", label="采购管理", description="采购订单、采购入库与退货")

@proc.entity(kind="document")
class PurchaseOrder(Entity):
    supplier_id: Ref[Partner] = field(...)  # 天然跨模块强类型引用！

@proc.service
class ProcurementService(Service): ...

# domain/__init__.py
from ._onto import huaxia_erp
from . import master_data, procurement, sales, warehouse, finance  # 显式注册加载
```

**`DomainModule` 核心设计约束**：
1. **单事务与全局红线不变**：所有 `@mod.entity` / `@mod.service` / `@mod.role` / `@mod.invariant` / `@mod.action` 最终仍注册在同一个 `Ontology` 实例上，同时记录 `module: str | None` 元数据；`Ref[T]`、跨实体事务和 `@invariant` 100% 透明互通。
2. **文件/模块装载兼容**：`check_pim_gates`、`inspect_ontology`、`loader.py` 继续接受单文件或包入口（`domain/__init__.py`），子进程隔离纯净度检查覆盖同一包下所有已导入的子模块文件（防止把违法 `import sqlalchemy` 藏进子模块绕过 Gate 1）。
3. **`inspect_ontology` 类图自动分层**：
   - 当本体未划分模块或实体数 ≤ 8 时，保持单张完整 `domain_model`（零变化）；
   - 当声明了 ≥2 个模块且实体数 > 8 时，额外输出：
     - **`module_overview`（L1 模块依赖总览）**：每个模块一个清晰框体（标出核心实体数与职责），模块间仅画聚合依赖箭头（如 `采购管理 --> 主数据档案`、`财务核算 --> 采购管理`）；
     - **`module_class_diagrams: dict[str, str]`（L2 分模块类图）**：每个模块一张聚焦类图（3~6 个实体，跨模块引用实体仅以极简占位外部类 `<<外部模块>>` 呈现，绝不重复展开其全部字段）。
4. **M0 工作台导航受益**：当实体数 > 8 且存在 `module` 元数据时，`Role` 卡片的「业务对象快查」自动按模块折叠分组，同时按 `kind` 排序（单据优先、台账次之、档案置后）。

---

## 6. 支柱三：业务协同图去噪与 L1/L2 价值流变焦（根治认知过载）

### 6.1 投影算法四项硬性去噪（[dsl_mermaid.py](file:///Users/guci/work/openontology_v2/openontology/dsl_mermaid.py)）

即使在没有任何新注解的存量本体上，以下四条规则立即生效：

1. **切断 `master` → `document` 笛卡尔积参照边**：
   - 修正 `dsl_mermaid.py:812-822`：构建 `creators_by_entity` → `sem["requires"]` 活动依赖边时，**跳过所有 `kind == "master"`（或启发式判定为主数据）的被引用实体**。仅保留 `document → document`（如 `采购订单 → 采购入库单 → 供应商付款单`）与 `document → WorkItem` 的真实业务流转边。
2. **主数据维护动作独立分流**：
   - 仅操作 `master` 实体的建档、编辑、启停、归档动作，从交易协同主干剥离，统一归入单独的 `master_data_governance` 视图（或仅在独立主数据管理系统中作为主图展示）。
3. **系统同步胶水剥离（兼容旧本体）**：
   - 随着支柱一落地，新本体已不存在此类动作；对尚未重构的旧本体，凡 `roles` 仅包含外部 `ServiceInterface` / `"admin"` 且无任何内部 `Role` 授权的同步/回写动作，从 `business_process` 剔除，改在 `service_boundary`（外部集成边界图）体现，彻底消灭 `LANE_CORE_FLOW` 噪音泳道。
4. **逆向异常终态降维**：
   - 单实体的 `作废 / 取消 / 强制结单 / 反审核` 不再在跨岗协同图中各自派生独立结束圆圈（`BP_END_*`）和双向回环箭头；协同图只保留**正向主干流转 + 跨岗/外部异步派单（`WorkItem`）+ 外部业务网关调用（`ServiceOutbox`）**，单据全部逆向分支统一在各自的 `stateDiagram-v2` 中精确呈现。

### 6.2 L1 / L2 两级价值流变焦与可选 `@onto.flow(...)`

当降噪后的业务协同图节点数仍超过阈值（默认 **> 18 个动作节点**或 **≥ 3 条独立主干链**）时，`inspect_ontology` 自动启用 **L1 / L2 两级变焦**（小本体 ≤ 18 节点仍输出单张清爽协同图，不增加阅读跳转成本）：

1. **L1 价值流全景图（`value_stream_overview`，硬控 ≤ 12 节点）**
   - 粒度从「动作级」收敛到「**岗位 × 核心单据级**」：每个节点代表某岗位主导的一类核心单据阶段（如 `采购专员：采购订单`、`仓库管理员：采购入库`、`财务会计：供应商付款`），边只画跨岗单据衔接与异步待办交接。一眼看清全企业有哪几条业务大动脉。
2. **L2 端到端场景泳道图（`process_flows: dict[str, str]`，每张硬控 ≤ 15 节点）**
   - **默认全自动切片（零建模成本）**：在降噪后的 `document` 依赖图上，按弱连通分量 / 根单据汇聚链（如以 `PurchaseOrder` 为根的采收入付链、以 `SalesOrder` 为根的销发收核链、独立 `StockTransferDoc` / `FinanceVoucher` 链）自动切出 2~4 张端到端跨岗泳道图；当两条链通过异步 `WorkItem` 弱关联（如 `SalesOrder` 触发 `ReplenishmentTask` 给 `ProcurementSpecialist`）时，在 O2C 图中以跨流跳出节点 `↗ 触发采收入付流` 优雅衔接，避免把整张采购网拽进来。
   - **可选显式声明 `@onto.flow(...)`（大型项目精细控图）**：
     ```python
     onto.flow(
         "p2p",
         title="采收入付主流程（P2P）",
         description="采购下单、大额审批、收货入库到供应商付款核销",
         entities=(PurchaseOrder, PurchaseStockDoc, FinanceVoucher),
         work_items=(ApprovalTask,),
     )
     onto.flow(
         "o2c",
         title="销发收核与以销定购（O2C）",
         description="销售报价下单、破价特批、缺货补采协同、出库到客户收款核销",
         entities=(SalesOrder, SalesStockDoc, FinanceVoucher),
         work_items=(ApprovalTask, ReplenishmentTask),
     )
     ```
     声明 `onto.flow(...)` 后，蓝图引擎严格按建模师定义的企业业务流名称与边界生成 L2 泳道图，且 `oo-builder` / `oo-team` 的四段式蓝图汇报自动逐流展示。

---

## 7. 对 `huaxia_erp` 的量化瘦身预期（改造前 vs 改造后）

| 指标 | 现状（`huaxia_erp` 当前版） | 按本 RFC 改造后预期 | 改善幅度 |
| :--- | :--- | :--- | :--- |
| **PIM 同步污染字段** | 22 个（`external_id` / `external_doc_no` / `sync_status` / `sync_revision`） | **0 个**（全归 PSM `Crosswalk` + `ontology_sync_links`） | **-100%** |
| **PIM 同步污染动作** | 17 个（12 回写/反审确认 + 5 `upsert_*_from_external`） | **0 个**（全归 PSM `bind_sync_rule` + 复用纯业务动作） | **-100%** |
| **PIM 领域文件结构** | 单文件 201 KB / ~4,100 行 | 5~6 个模块文件，每文件 ~400~700 行 | 可读性跃升 |
| **单张协同图复杂度** | 1 张巨图：**84 节点 / 210 连线** | L1 全景 **~9 节点** + 3 张 L2 价值流泳道图，每张 **8~14 节点 / 10~18 连线** | **单图减噪 > 85%** |
| **类图复杂度** | 1 张巨图：17 实体 / 30+ 箭头 | L1 模块总览（5 模块）+ 5 张 L2 模块类图（每张 2~4 实体） | 零单屏过载 |
| **操作员视角纯净度** | 业务卡片混入外部单号/同步状态技术字段 | **对业务员 100% 隐形**（仅 FDE 诊断与死信运维告警可见） | 彻底落实 PSM 透明 |

---

## 8. 安全性、兼容性与既有门禁对齐

1. **100% 向后兼容**：
   - 所有存量本体（`facility`、`o2c`、`retail_o2c`、`erp_procurement`、`equip_lease` 等）不加 `kind` / `module` / `flow` / `bind_sync_rule` 仍完全正常运行，既有测试与三支柱门禁零破坏；
   - `dsl_mermaid.py` 保留原有 `overview` / `service_boundary` / `domain_model` / `business_process` / `state_diagrams` 键名，新增 `module_overview`、`module_class_diagrams`、`value_stream_overview`、`process_flows` 作为增量字段。
2. **安全膜无盲区**：
   - `SyncRule` 产出的 Outbox 载荷在入库、日志、死信与 FDE 诊断中，复用既有 `collect_masked_fields` + `_collect_stored_masked_values` 全链路脱敏，绝不因声明式规则绕过脱敏防线；
   - `origin="psm_sync"` 的同步记录与 `ontology_sync_links` 默认不对 M0 业务卡片与 `dry_run` 预演暴露（严格落实 PSM 透明）；公开面（`surface="public"`）与外部邮箱（`surface="mailbox"`）同样零可见；
   - `Gate 1` 纯净度检查递归覆盖 `onto.module(...)` 拆分后的全部同包 Python 模块。
3. **Gate 5 防膨胀约束**：
   - PSM 声明式同步引擎单独建新模块 `openontology/runtime/sync_rules.py`（不往 `engine.py` 堆砌数百行）；
   - Mermaid 价值流切片与分模块类图单独拆分 `openontology/dsl_mermaid_views.py`；
   - M0 卡片协议与双端前端零新增外部同步角标代码（确保 `_m0_worker.py <= 3100`、`renderer.js <= 3300`）。

---

## 9. 分阶段实施路线图与验收门禁

建议按投入产出比与架构依赖顺序分 **4 个独立可验收阶段** 推进：

### Phase 1：协同图去噪 + 闭合实体原型 `kind` + L1/L2 自动价值流切片（高 ROI 优先）
- **改动**：`openontology/dsl.py`（`@onto.entity(kind=...)` + `infer_entity_kind`）、`openontology/dsl_mermaid.py` + `dsl_mermaid_views.py`（4 项去噪规则 + L1 `value_stream_overview` + L2 自动 `process_flows` + 可选 `onto.flow(...)`）、`openontology/mcp/builder_tools.py`（透出新视图）。
- **验收**：对现有 `huaxia_erp` 零改代码直接运行 `inspect_ontology`，验证协同图节点/边数锐减且真实 Chromium DOM 几何检测（文本溢出/节点碰撞/子图标题碰撞）全为 0；全套存量测试全绿。

### Phase 2：PSM 声明式事务同步（`SyncRule`）+ `Crosswalk` 自动回绑 + FDE 诊断工具
- **改动**：新增 `openontology/runtime/sync_rules.py`；接入 `engine.py` `SAVEPOINT` 钩子（按 `origin="psm_sync"` 静默隔离业务员 `dry_run` 预演）与 `_dispatch_service_outbox` 自动回绑；升级 `adapters.py` `BidirectionalSyncAdapter` 支持 `create_action` / `update_action` 无双胞胎上行；`fde_tools.py` 与 `falsifier.py` 接入 `ontology_sync_links` 运维诊断与物理对账；`dsl.py` 增加 `Gate3_PIM_Sync_Pollution_Advisory` 软告警（RFC-0003 卡片协议与前端零改动）。
- **验收**：TDD 覆盖原子回滚、业务员 `dry_run` 与 `Entity` 卡片零技术泄露、沙盘静默熔断、反审核自动查 `Crosswalk` 撤单、死信故障灯脱敏与波普尔 `ΔS_ext` 证伪。

### Phase 3：静态分治 `onto.module(...)`（多文件挂载 + 分模块类图 + M0 分组导航）
- **改动**：`openontology/dsl.py`（`DomainModule` 与 `onto.module(...)` + 多模块 Gate 1 扫描）、`dsl_mermaid_views.py`（`module_overview` + `module_class_diagrams`）、M0 `Role` 卡片按模块与 `kind` 分组导航。
- **验收**：多文件纯 PIM 拆包本体通过 `check_pim_gates`、跨模块 `Ref` 与全局 `@invariant` 正常生效，L1/L2 类图真渲染零溢出，M0 工作台分组清晰。

### Phase 4：样板重构、手册升级与 `correctness-loop` 验收
- **改动**：更新 [user_manual.md](file:///Users/guci/work/openontology_v2/docs/user_manual.md) 与 `oo-builder` / `oo-fde` 技能规程（废除“往 Entity 塞 `record_erp_po_number` / `upsert_*_from_external`”的旧示范）；选定样板本体落地纯洁 PIM + `onto.module` + `bind_sync_rule` 全链路验证，跑通全量门禁。

---

## 10. 待你拍板的 3 个关键设计决策

在进入任何编码之前，请确认以下 3 处细节取舍：

1. **决策 A（`SyncRule` 触发条件表达方式）**：
   - **选项 1（推荐）**：声明式字段优先（`entity` + `on_transition=(from_states, to_states)` / `on_create=True`）+ 可选轻量 `when=lambda ctx: ...` 补丁条件——兼顾可读性、静态体检（`verify_wiring` 可静态盘点哪些状态边已绑同步规则）与灵活性；
   - **选项 2**：纯回调 `match=lambda diff, ctx: bool`——灵活但 FDE 静态工具难以静态盘点覆盖面。
2. **决策 B（未标 `kind` 的旧本体是否启用启发式推断）**：
   - **选项 1（推荐）**：显式 `@onto.entity(kind=...)` 永远优先；未标注时在蓝图投影中启用温和的启发式推断（仅用于剔除 `master` 笛卡尔积边），让所有存量本体立刻享受降噪红利；
   - **选项 2**：严格显式，只有标了 `kind="master"` 才降噪（更保守，但存量旧本体默认仍画旧图）。
3. **决策 C（落地顺序）**：
   - **选项 1（推荐）**：按 Phase 1 → Phase 2 → Phase 3 → Phase 4 顺序推进（先把视觉认知过载止血，再做 PSM 同步核心归位，再加多文件模块）；
   - **选项 2**：先做 Phase 2（PSM 声明式同步彻底净化 PIM），再做 Phase 1 + Phase 3（原型、模块与蓝图分层）。
