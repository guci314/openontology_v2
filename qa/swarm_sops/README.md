# OpenOntology v4 对抗评审团 · 版本化角色 SOP 资产库

本目录存放 `/swarm` 对抗评审团（及 `run_workflow` 自动化流水线）共用的**独立版本化角色 SOP**。
核心设计遵循四条原则：

1. **仓内 QA 隔离**：独立存放在 `qa/swarm_sops/`，与产品自身加载的 `plugins/` / `openontology/` 严格隔离，防止同源污染。
2. **`brief` 只做指针**：因为 `swarm add` 不支持独立 `system_prompt`，所有成员启动时的 `brief` 仅引用对应 SOP 文件路径，消除临时手写遗漏。
3. **感官覆盖矩阵（Sensory Coverage Matrix）**：
   - 视觉产物（M0 四卡片 UI、Mermaid 蓝图 SVG/PNG）→ 必须**真实渲染 + DOM 几何碰撞/溢出硬检 + 多模态看图**，严禁用文本代替像素；
   - AI 自主能力（`@sop`、内部岗位异常恢复）→ 必须**先探测环境密钥再实跑 `run_brain_simulation`**，严禁凭假设跳过；
   - 外部协议面（HTTP/Webhook、双向同步、沙盘外写熔断）→ 必须**打真协议端点 + 故障注入**。
4. **盲区质询官（Meta-Auditor）+ 双层棘轮（Double Meta-Ratchet）**：
   - 每轮业务裁判交卷后，先由 `meta-auditor` 执行四问审计（覆盖面、感官方式、证据扎实度、SOP 缺口）；
   - **软件层棘轮**：真实缺陷沉淀为永久 TDD 回归单测；
   - **SOP 层棘轮**：凡漏检盲区同步写回本目录对应 SOP 文件并提交 Git，让裁判能力跨轮次单调进化。

## 成员编组（7 角色）

| 角色名 | 定位 | 视角 | SOP 文件 |
| :--- | :--- | :--- | :--- |
| `planner` | 场景设计师 | 产品与业务压力剧本 | [planner.md](./planner.md) |
| `eval-domain` | 领域建模客户裁判 | 严格黑盒（建模 + 真渲染 Mermaid + 脑内仿真） | [eval-domain.md](./eval-domain.md) |
| `eval-fde` | 企业系统集成裁判 | 严格黑盒（接线 + 真 HTTP/同步/故障注入） | [eval-fde.md](./eval-fde.md) |
| `eval-ops` | 一线操作员易用性裁判（**双界面并发**：`eval-ops-agy` Antigravity MCP Apps × `eval-ops-dsh` DSH 右侧边栏并行验证） | 严格黑盒（真浏览器四卡片 + 截图时间线） | [eval-ops.md](./eval-ops.md) |
| `eval-code` | 静态代码与架构审计裁判 | 白盒只读（安全 / 并发 / 红线 / 代码洁癖） | [eval-code.md](./eval-code.md) |
| `meta-auditor` | 盲区质询官 | 独立元审计（审裁判漏测/感官/证据 + SOP 棘轮） | [meta-auditor.md](./meta-auditor.md) |
| `generator` | M2 研发实现者 | 仅按拍板落地 M2 + TDD + 严守防泄题纪律 | [generator.md](./generator.md) |
