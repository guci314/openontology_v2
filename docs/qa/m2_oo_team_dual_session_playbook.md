# M2 平台底座 × `oo-team` 双会话全自动正确性闭环操作手册

> **适用范围**：OpenOntology v4 平台内核仓（`/Users/guci/work/openontology_v2`）自举演进与跨行业底座回归。
> **配套规范**：[正交多场景验收矩阵](./m2_orthogonal_acceptance_matrix.md) · [`oo-m2` 技能](../../plugins/antigravity-openontology/skills/oo-m2/SKILL.md) · [`oo-team` 技能](../../plugins/antigravity-openontology/skills/oo-team/SKILL.md)

---

## 1. 为什么要拆成两个会话？

| 维度 | 会话 A：M2 平台底座工程师（`oo-m2`） | 会话 B：业务交付与黑盒验收团队（`oo-team`） |
| :--- | :--- | :--- |
| **认知边界** | 仅负责 M2 通用底座（`openontology/`、双端 UI 源码与打包、`tests/`、`scripts/`），**严禁修改 `examples/` 或写行业特判** | 负责具体业务场景落地（`Builder` / `AI-FDE`）、零剧透黑盒客户浏览器实盘验收、账本 X 光与独立只读盲点审查员（`Blind-Spot Meta-Auditor`）`SIGN_OFF` |
| **验证手段** | 下限轴确定性门禁：JS 单测（Antigravity + DSH）、Python 匿名棘轮、六大架构边界门禁（Gate 1–6）、18s 零 LLM 多场景 Chromium UI 硬预言机（`scripts/verify_m2_ui_oracles.py`） | 上限轴真客户验收：真实 1440×900 浏览器多角色走穿业务全链路、独立只读盲点审查员裁决 `SIGN_OFF` / `VETO_BACKFILL` |
| **与用户交互** | 与你讨论元模型架构、RFC、通用平台能力演进 | 与你讨论业务蓝图、行业落地与交付验收 |
| **协作通道** | 通过共享状态文件 `.openontology/peer_sessions.json` + `send_message` **全自动双向派单/回执，无需人工中转** | 验出 M2 共性缺陷自动发缺陷单给会话 A；收到修复回执后自动重启工作台进入下一轮复测直至 `SIGN_OFF` |

```mermaid
sequenceDiagram
    participant U as 用户
    participant M2 as 会话 A (oo-m2 平台底座)
    participant REG as .openontology/peer_sessions.json
    participant OT as 会话 B (oo-team 黑盒验收)
    participant AUD as 独立只读盲点审查员

    U->>M2: 启动并登记 m2_session_id
    M2->>REG: 写入 m2_session_id
    U->>OT: 启动并登记 oo_team_session_id
    OT->>REG: 写入 oo_team_session_id

    U->>M2: 提出 M2 底座改造需求
    M2->>M2: 通用实现 + 双端重打包 + Gate 1-6 + 18s UI硬预言机
    M2->>OT: send_message 委托正交多场景黑盒验收

    loop 自动收敛（最多 3 轮，零人工介入）
        OT->>OT: 启动隔离工作台 + 黑盒客户全链路探索 + 账本 X 光
        OT->>AUD: 提交客户报告 + 截图 + 账本 X 光
        alt 发现 M2 共性缺陷 (VETO_BACKFILL)
            AUD-->>OT: 退回并分层标注 M1/M2 缺陷
            OT->>M2: send_message 派发结构化 M2 缺陷单
            M2->>M2: 通用根因修复 + 匿名棘轮 + 双端打包 + 全门禁验真
            M2->>OT: send_message 发送修复回执并唤醒复测
        else P0=0 且 P1=0 且无盲区
            AUD-->>OT: SIGN_OFF
        end
    end

    OT->>M2: send_message 回传全场景 SIGN_OFF 总表
    M2->>U: 提交最终交付与多场景验收总汇报
```

---

## 2. 三种启动构造方式（直接复制首句即可）

> **前置条件**：所有会话的工作区根目录都必须是 **`/Users/guci/work/openontology_v2`**（不能开在 `examples/` 子目录或外部客户目录，否则既无法共享 `.openontology/peer_sessions.json`，也会触发外部目录禁止修改 M2 底座的硬闸门）。

### 方式一：标准双窗口协作（最推荐）

适合一边在窗口 A 讨论 M2 底层架构，一边由窗口 B 持续跑多场景黑盒验收。

1. **打开窗口 A（M2 平台底座工程师）**，首句粘贴：

```text
按 oo-m2 技能进入 M2 平台底座模式，先把本会话 ID 更新登记到 .openontology/peer_sessions.json 的 m2_session_id，准备承接平台架构研发以及来自 oo-team 的自动缺陷单。今天我要做的是：<填写你的 M2 改造需求>
```

2. **打开窗口 B（`oo-team` 业务与黑盒验收团队）**，首句粘贴：

```text
按 oo-team 技能进入三阶段研发与实盘黑盒验收模式，先把本会话 ID 更新登记到 .openontology/peer_sessions.json 的 oo_team_session_id。待命接收来自 M2 会话的多场景正交验收委托（参考 docs/qa/m2_orthogonal_acceptance_matrix.md）；验收中发现的任何 M2 底座共性缺陷直接通过 send_message 自动派给 m2_session_id，收到修复回执后自动重启工作台复测直至 SIGN_OFF，全过程无需我介入中转。
```

3. **后续日常用法**：
   - **从 M2 发起**：直接跟窗口 A 聊需求、改底座；A 改完并跑绿本地门禁后会自动唤醒窗口 B 跑正交验收。
   - **从业务发起**：直接让窗口 B 建新行业本体或验收指定场景；B 验出 M2 共性缺陷会自动派单给窗口 A 修，修完自动复测。

---

### 方式二：单窗口自举拉起（最省操作）

只需要手动开 **1 个 M2 窗口**，让它用内置 `conversations` 技能自动创建第二个 `oo-team` 窗口并写入配对文件：

```text
按 oo-m2 技能进入 M2 平台底座模式，先将本会话 ID 写入 .openontology/peer_sessions.json 的 m2_session_id，并用 conversations 技能在当前工作区自动新建一个 oo-team 验收会话（将其 ID 同步写入 oo_team_session_id，首句指令为按 oo-team 技能待命承接 M2 正交多场景黑盒验收并自动双向闭环）。配对完成后我们开始做：<填写你的需求>
```

---

### 方式三：纯业务交付单窗口模式（策略 B 自动兜底）

如果本次只关注业务交付与验收、不需要在独立窗口里讨论 M2 架构，只需开 **1 个 `oo-team` 窗口**：

```text
按 oo-team 技能执行业务交付与正确性闭环验收。本次不连接独立 M2 会话（如 .openontology/peer_sessions.json 存在旧 m2_session_id 请先清空），若验收中发现 M2 平台底座共性缺陷，走策略 B 自动拉起认知隔离的 M2 子代理修复、重打包并自动复测直至 SIGN_OFF。我要验收/交付的是：<行业场景>
```

---

## 3. 共享配对文件协议（`.openontology/peer_sessions.json`）

该文件位于仓库根目录下且已在 `.gitignore` 中排除（严格遵守 Gate 6 卫生门禁，绝不入库）：

```json
{
  "m2_session_id": "<当前活跃 M2 会话的 UUID>",
  "oo_team_session_id": "<当前活跃 oo-team 会话的 UUID>",
  "qa_charter": "docs/qa/m2_orthogonal_acceptance_matrix.md",
  "updated_at": "2026-12-30T13:50:00+08:00"
}
```

### A+B 自动寻址规则
- **策略 A（直连在线对端）**：发送方读取 `.openontology/peer_sessions.json` 中对应的 `m2_session_id` 或 `oo_team_session_id`，直接调用 `send_message` 唤醒对端自动执行。
- **策略 B（离线兜底）**：当目标字段为空或 `send_message` 不可达时：
  - `oo-team` 自动通过 `invoke_subagent(TypeName="self", Role="OpenOntology M2 Platform Engineer")` 拉起认知隔离 M2 子代理；
  - `oo-m2` 主动汇报用户，或按授权用 `conversations` 新建 `oo-team` 会话。

---

## 4. 双方报文约定与退出闸门

### 4.1 `oo-team` → `M2` 缺陷派单格式
每条缺陷需包含：
1. **严重级别**：`P0`（安全越权/错账/数据污染/阻断主链路） / `P1`（高频错挂/表单防呆/宽表裁切/状态误导） / `P2`（顺手体验优化）；
2. **复现场景与现象**：具体角色、操作路径与期望行为；
3. **现场证据路径**：黑盒浏览器 1440×900 全窗口截图路径或失败的回归单测位置；
4. **通用化要求**：只提跨行业机制期望，不要求在 M2 中针对单个案例写特判。

### 4.2 `M2` → `oo-team` 修复回执格式
修复完成后须一次性交付：
1. **通用机制修复清单**（文件 + 根因 + 通用机制）；
2. **永久匿名回归棘轮**（后端 `tests/test_*.py` + 前端 `plugins/antigravity-openontology/ui/test/render.test.mjs`）；
3. **双端重打包确认**：Antigravity MCP App（`openontology/mcp/assets/m0_cards_app.html`）与 DSH 侧边栏（`plugins/dsh-openontology-m0/lib/client.js`）同步重打包；
4. **全量门禁结果**：JS 单测（AGY + DSH）、Python 行业测试 + Gate 1–6（`tests/test_architecture_boundaries.py`，含 Gate 5 核心文件行数红线）、18s 多场景 Chromium UI 硬预言机（`scripts/verify_m2_ui_oracles.py`）；
5. **隔离确认**：明确声明零触碰 `examples/` 业务代码，并指示 `oo-team` 立即重启临时工作台进入下一轮复测。

### 4.3 何时打扰用户（唯一 3 种退出条件）
闭环运行期间双方严禁就“要不要派单/要不要重测”中途打断用户，仅在以下 3 种情况主动向用户汇报：
1. 目标场景全部获得独立只读盲点审查员 **`SIGN_OFF`**（汇总最终成果与现场证据）；
2. 遇到必须由人拍板的**业务规则/架构取舍**；
3. 单场景达到 **3 轮硬上限** 仍未收敛（如实列出残余项交由用户决策）。

---

## 5. 常见踩坑与排查清单

| 常见坑 | 现象 | 正确处理 |
| :--- | :--- | :--- |
| **1. 旧会话 ID 残留** | 新开窗口后消息被发到昨天或上一轮的旧窗口，新窗口毫无反应 | 每次新开双窗口，**两个窗口首句都必须先覆写更新** `.openontology/peer_sessions.json`；或干脆直接复用原窗口执行 `/compact` 后接着干活 |
| **2. 工作区开错目录** | 提示“外部客户目录严禁修改 M2 底座”或找不到对端配对文件 | 确保两个窗口的工作区均设为 `/Users/guci/work/openontology_v2` |
| **3. 验收未重启工作台进程** | M2 已修复并重打包，但浏览器复测仍复现旧 bug | `oo-team` 收到回执后必须先 `manage_task(kill)` 杀掉旧临时工作台进程，再用全新隔离 SQLite 库重启 `workbench_harness`；同时绝不误杀用户正在体验的常驻端口（如 `18770`） |
| **4. 漏跑 `examples/` 既有棘轮** | M2 通用改动过了平台单测，但在某个业务例子的专项测试红灯 | M2 在涉及卡片/Diff/运行态通用结构改动时，将相关 `examples/<slug>/tests/` 与 `tests/test_architecture_boundaries.py` 串联同进程跑绿后再发回执 |
| **5. 前端只打包了一端** | Antigravity 卡片正常，但 DSH 侧边栏样式/交互落后一版 | 每次改完 `plugins/antigravity-openontology/ui/src/` 必须同步执行两端构建：`antigravity-openontology/ui/build.mjs` + `dsh-openontology-m0/build.mjs` |
