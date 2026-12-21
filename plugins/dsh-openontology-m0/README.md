# dsh-openontology-m0

DeepSeek Harness（DSH）专用 **OpenOntology v4 M0 运行态插件**，一站提供两项能力：

1. **三卡片确定性渲染器（浏览器半 `lib/client.js`）**
   自动识别对话中的 ` ```oo-card ` 代码块（RFC-0003 `oo.card/v1` 协议），渲染为三张结构化符号主义卡片（支持 `卡片 / JSON` 切换与 `SANDBOX` 水印警示）：
   - **`Role` 卡片**：人类上岗工作台（身份与 `rls_tags`、待办 `WorkItem` 收件箱、`@sop` 与快捷能力）
   - **`Entity` 卡片**：对象详情（FSM 状态轨高亮当前态与合法下一跳、`🔒 masked` 脱敏标记、`Ref[T]` 引用、本对象可用动作）+ 表格视图 + 聚合 KPI 视图
   - **`Service` 卡片**：只读 `Service.@op(readonly=True)` 结果、`dry_run` 字段级 Before/After Diff 预览（附 `params_hash` 确认按钮）、`COMMITTED` 回执与 `REJECTED` 规则拦截卡
2. **物理禁文件/禁 Shell 的 `oo-m0` 专用 Preset（`cordis.patch.yml`）**
   通过 `@deepseek-ai/dsh-agent-preset` 声明 `id: oo-m0`：不挂载任何 `tool-fs` 或 `bash`/`terminal` 插件，从宿主层确保上岗的业务 `Role` 物理上只能经 `oo-m0` MCP 操作本体论。

## 安装到本机 DSH Web Profile

```bash
dsh plugin add file:/Users/guci/work/openontology_v2/plugins/dsh-openontology-m0
```

安装重启后：
- 在 DSH 新建会话并将顶部 Preset 切为 **`oo-m0`**（纯本体论运行态，零文件/Shell 工具），**无需输入 `/oo-run`，直接用自然语言即可开办业务**；
- 任何 `oo-m0` 工具返回的 ` ```oo-card ` 均自动渲染为可交互三卡片。
