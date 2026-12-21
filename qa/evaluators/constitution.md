# OpenOntology v4 产品理念宪法（Vision Constitution）

> **治理原则**：本宪法由产品理念提出者锁定，由 **共享 Scenario Planner + 宪法分诊闸门** 严格执行。
> **核心铁律**：所有 M1（具体行业本体）与 M0（运行态测试数据）均为**一次性可丢弃的压测载体**；一切平台演进必须抽象并沉淀在 **M2 元模型 / Builder / PSM Runtime / FDE / M0 通用三卡片框架** 层。

---

## 第一章：架构不可动摇的五条硬红线

1. **M2 极简纯心灵（Pure PIM Purity）**
   - `domain/` 永远只表达业务概念：`Entity`、`Service`、`Role`、`ServiceInterface`、`AgentInterface`、`WorkItem`、`Value`、`@action`、`@invariant`、`@sop`、`@rule`。
   - 严禁将数据库、HTTP/REST、队列、框架路由、或 UI 布局代码污染进 M2 元模型。
2. **身心严格分离（Mind vs Body Separation）**
   - 心灵（`domain/`）管业务语义与不变量，由 `openontology_builder` 验真；
   - 身体（`runtime/`）管持久化、网关、同步/推送适配与时钟，由 `openontology_fde` 验真；
   - 外围系统故障、同步脏数据、重试/死信属于**身体层（PSM/Runtime）**职责，绝不能反过来污染心灵层。
3. **Agent 只能经本体论操作世界（Governed OSDK Only）**
   - 任何内部岗位（人类或 AI Agent）及外部公网调用，必须 100% 经受控 OSDK / RuntimeGateway 执行；
   - 严禁绕过事务、状态机、不变量、RLS、脱敏与不可篡改账本；
   - Anti-side-channel 红线：脱敏字段（`masked=True`）绝不允许通过查询、排序、搜索、报错或默认审计账本发生任何侧信道泄漏。
4. **M0 界面范式：三卡片 + 对话分工（3-Card + Chat Split）**
   - **三卡片（Role / Entity / Service）只承接高频、确定性、强约束交互**：数据浏览/搜索/筛选/排序、主从全景穿透、受控参数表单（外键下拉/枚举/自动编号）、沙盘双哈希试算预览与确认、待办收件箱与联动跳转；
   - **长尾、模糊、跨表归因、自然语言探索与批处理编排**留给 `oo-run` 自然语言对话代理，严禁把三卡片膨胀成传统重型 ERP 报表/BI/拖拽低代码平台。
5. **面向中国最终客户的纯中文体验**
   - 面向业务用户的卡片、状态标签、四段式 Mermaid 蓝图、报错提示必须使用自然流畅的中文业务语言，绝不裸露底层数据库异常堆栈或源码黑话。

---

## 第二章：M1 → M2 抽象与分诊规则（Planner Triage Protocol）

每一条来自 3 个黑盒 Evaluator（界面 / 建模 / FDE）的原始发现，必须经过以下 4 选 1 裁决：

| 裁决类型 | 判定标准 | 后续动作 |
| :--- | :--- | :--- |
| **✅ 抽象入 M2 / 平台通用层（ACCEPT_M2）** | 属于跨行业共性能力缺口（如：复合明细行表单、静态门禁漏检、虚拟时钟推演、同步死信隔离、账本脱敏、通用卡片交互） | 剥离具体 M1 行业词汇，抽象为通用 M2 / Builder / Runtime / M0-Card 能力需求，移交 Generator 并固化永久回归探针 |
| **🔁 归入对话代理（DEFER_TO_CHAT）** | 属于低频、模糊或开放式分析诉求（如“帮我分析本季度最可能违约的 5 个客户”） | 明确留在 `oo-run` 自然语言代理，不污染三卡片 |
| **🗑️ 仅属一次性 M1 示例（DISCARD_M1）** | 仅涉及单个测试本体自身的业务字段/文案/规程（如“零售示例里某字段没写中文 docstring”） | **丢弃，绝不作为平台架构改造任务**（除非同时暴露了 M2 缺失的默认兜底能力） |
| **⛔ 违宪驳回（REJECT_UNCONSTITUTIONAL）** | 要求绕过 OSDK/RLS/脱敏、或在纯 PIM 里塞技术耦合、或把卡片膨胀为重型 BI | 直接驳回并记录理由 |
