---
name: oo-distill
description: "OpenOntology v4 行业母体库自动化蒸馏与黑盒验收流水线（薄壳 Skill + run_workflow 硬编排）：从 LLM 隐式世界模型一键蒸馏纯业务蓝图（domain/），自动完成运行态对接（runtime/ + 双世界对账探针），并在物理零剧透隔离的真实浏览器中循环执行黑盒客户验收 + 持久化账本 X 光 + 独立只读盲区质询官（Meta-Auditor）终审直至 SIGN_OFF；支持单行业交付与多行业并行扇出。"
---

# OpenOntology v4 行业本体自动化蒸馏与验收（`oo-distill`）

本 Skill 是 **RFC-0005 神经-符号本体蒸馏流水线** 与 **外循环黑盒客户验收（Correctness Loop）** 的统一入口，采用**两层解耦架构**：
- **薄壳交互层（本 Skill）**：面向中国业务客户与架构师，负责确认行业边界、法域锚点、验收深度（仅蒸馏纯蓝图 / 全链跑到真实浏览器 `SIGN_OFF`），启动硬编排工作流，并将最终业务结果、证书与留证截图以清晰自然中文交付；
- **硬编排执行层（`run_workflow` 脚本）**：位于 `scripts/distill_and_accept.py`，用 Python 代码硬锁物理级零剧透隔离、确定性门禁、3 轮迭代硬上限、平台底座防私改熔断以及多行业并行扇出。

## 与 `oo-team` 的分工边界
- **`oo-distill`（工业化母体工厂）**：适用于从零快速蒸馏高先验密度行业母体库（招投标、财政专项资金、医保结算、政务许可、国企集采等），全自动跑完蒸馏→接线→真实浏览器黑盒验收→`SIGN_OFF`，支持多行业并行。
- **`oo-team`（专家定制工作室）**：适用于低先验密度企业/政务私有特化规则，需要真人业务专家在蓝图闸门逐条拍板，或对接真实生产外部系统（飞书/老 ERP/生产库）。

## 执行步骤

### 第一步：极简范围确认（1 轮搞定，不啰嗦）
如果用户已明确给出行业名称、法域背景与目标（或直接说“自动选行业跑通”），直接进入第二步；否则仅确认 3 个关键参数：
1. **行业标识与名称**（支持同时给多个行业并行蒸馏）：如 `fiscal_grant`（政府财政专项资金审批与拨付治理）、`medical_insurance_settlement`（医保定点机构基金结算与飞检治理）；
2. **核心法域与制度锚点**：例如中国《预算法》/《医疗保障基金使用监督管理条例》/ 国企内控合规准则，以及需要重点压测的 3～5 条业务目标（正常全链 + 法定红线拦截 + 跨角色隔离 + 逆向退回/没收）；
3. **运行深度**：
   - `full_uat`（默认推荐）：Stage A 离线蒸馏 → Stage B 运行态装配与双世界对账 → Stage C 真实浏览器黑盒客户验收 + 账本 X 光 + 独立只读 Meta-Auditor `SIGN_OFF`（硬上限 3 轮）；
   - `pim_only`：仅跑 Stage A 离线蒸馏并签发纯业务蓝图与验证证书。

### 第二步：调用固化 `run_workflow` 脚本执行硬编排
**严禁手动在当前对话里直接“又改代码又扮演黑盒客户又自己签字”**！必须调用 `run_workflow` 执行固定脚本：

- `ScriptPath`：
  - 若在框架仓 `/Users/guci/work/openontology_v2` 内运行：`/Users/guci/work/openontology_v2/plugins/antigravity-openontology/skills/oo-distill/scripts/distill_and_accept.py`
  - 否则使用已安装插件路径：`/Users/guci/.gemini/config/plugins/openontology/skills/oo-distill/scripts/distill_and_accept.py`
- `Args` 示例（单行业）：
  ```json
  {
    "slug": "fiscal_grant",
    "industry_name": "政府财政专项资金申报、评审与拨付治理",
    "jurisdiction": "中国（《预算法》及财政专项资金管理办法）",
    "description": "覆盖专项资金政策额度配置、项目单位申报、形式初审、独立专家评审回避、预算批复与国库集中支付拨付、超预算/重复申报拦截、中期绩效核查冻结、违规追缴与公开公示全流程。",
    "output_root": "/Users/guci/work/openontology_v2/examples",
    "mode": "full_uat",
    "distill_rounds": 2,
    "exam_profile": "quick",
    "max_uat_rounds": 3,
    "screenshot_root": "<Artifact Directory Path>/scratch"
  }
  ```
  - 多行业并行扇出只需改传 `"industries": [{...}, {...}]` 数组，工作流会自动为每个行业分配独立本地端口与隔离数据库并行推进。
  - **验收档位、并发限流与安全隔离参数（可按需覆盖）**：
    - `uat_profile`（默认 `"release"`，可选 `"fast"`）：
      - `"release"`（母体库正式签收默认）：黑盒客户使用 `customer_model="inherit"` 强推理模型执行全量多岗位深度对抗验收（8～10 张留证截图，超时 `1800s`），守住跨岗位/跨时区/隐蔽状态死锁抓虫力；
      - `"fast"`（开发期快筛）：黑盒客户切换 `customer_model="flash"` + 15～30 步精干快筛（5～6 张截图，超时 `1200s`），`fde_model` / `fixer_model` / `auditor_model` 仍保留 `"inherit"`。
    - `stage_a_workers` / `max_total_stage_a_workers`（总预算默认 `4`）：Stage A 内部多线程并发受路由器全局信号量硬封顶，多行业并行扇出时自动按总预算均分（例如单行业 `4`、双行业各 `2`、四行业各 `1`），防止嵌套线程池放大触发上游 429 限流；显式传 `stage_a_workers` 可覆盖。
    - `browser_backend`（默认 `"auto"`，可选 `"ego-browser"` / `"playwright"`）与 `max_browser_concurrency`：
      - 单行业或显式指定 `"ego-browser"` 时，强制串行 `max_browser_concurrency=1`（防止共享桌面浏览器抢焦点/串标签）；
      - 多行业并行且并发 `>1` 时，`"auto"` 自动切为每行业独立无头 Playwright Chromium（`1440×900` 独立上下文），彻底物理隔离。
    - `incremental_backfill`（默认 `true`）：每轮工作台先优雅停机刷盘关闭 SQLite 句柄后再执行 X 光核查与库快照；仅在客户 `PASS`（0 P0/P1）、X 光 `CORROBORATED` 且真实文件树 SHA-256 校验确认 Fixer 零代码改动时，下轮才继承实单库增量补测（凡有真实文件变更或 P0/P1 失败一律重置空库并重跑确定性门禁）。
  - **弱网/代理防卡死与自动重试参数（均自带安全默认值，可按需覆盖）**：
    - `agent_retries`（默认 `3`）、`stage_a_retries`（默认 `3`，重试自动附加 `--resume` 复用已落盘中间产物）；
    - `heartbeat_seconds`（默认 `90` 秒输出进度心跳，含截图数与 DB 增长量）；
    - `customer_idle_timeout_seconds`（`release` 默认 `420` 秒 / `fast` 默认 `300` 秒无 DB 写入且无新截图自动判卡死、销毁脏沙箱并重启重试；设为 `0` 关闭）；
    - `fde_timeout_seconds`（`1200`）、`customer_timeout_seconds`（`release` `1800` / `fast` `1200`）、`auditor_timeout_seconds`（`600`）、`fixer_timeout_seconds`（`1200`）；
    - `resume: true`：跨进程/断网重跑时直接跳过已完成并落盘的 Stage A 与已过门禁的 Stage B。

### 第三步：处理终态并向客户交付中文验收报告
根据 `run_workflow` 返回的结构化结果分三种情况汇报（对外汇报严守纯中文业务语言，不暴露内部工具名或源码黑话，除非用户主动追问源码细节）：
1. **`SIGN_OFF`（准予放行）**：汇总行业蓝图核心能力、多轮真实浏览器验收演进表（动作覆盖率、外发 0 死信、双世界对账 0 差额）、棘轮修复的缺陷与永久回归测试、留证截屏链接及剩余轻微 P2 备忘。
2. **`PLATFORM_DEFECT_ESCALATION`（触发平台底座熔断）**：工作流已按红线停止且未私改共享底座；清晰列出定位到的平台级共性缺陷诊断，请框架开发者修复底座后再一键续跑（传 `"skip_stage_a": true` 跳过已完成的离线蒸馏）。
3. **`MAX_ROUNDS_EXCEEDED`（触达 3 轮上限）**：如实披露已通过项与剩余未闭环阻断项，严禁粉饰放行，交由人类架构师决策。
