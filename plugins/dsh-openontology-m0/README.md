# dsh-openontology-m0

DeepSeek Harness（DSH）专用 **OpenOntology v4 M0 运行态插件（v0.2.0）**，与 Antigravity 版共享同一套四卡片渲染引擎（`plugins/antigravity-openontology/ui/src/renderer.js` + `focus_sync.js` + `styles.css`），实现中国客户可完全私有化部署的 **「左侧 Agent + 右侧确定性 UI + 双向焦点同步」** 双栏工作台：

1. **DSH 原生右侧边栏工作台（`sidebarRightTabs` + `sidebar.right.pane.tab`）**
   - 直接注册为 DSH 右侧常驻标签页（`OpenOntology 工作台`），支持岗位切换、业务单据钻取、多行明细表、FSM 状态轨、双哈希预演确认、`Mailbox` 收件箱与沙盘演练模式；
   - 对话流内的 ` ```oo-card ` 卡片同时升级为同源渲染，并附带「📌 在右侧工作台打开」一键联动按钮。
2. **宿主直连 MCP 桥接（`lib/index.js` · `ctx.webServer` + `ctx.tools`）**
   - 注册 `/api/oo-m0/call-tool`（白名单受控直调 `mcp__oo-m0__*`，毫秒级确定性响应、零 LLM 中转、零 Token 消耗）；
   - 注册 `/api/oo-m0/focus-context` + 动态 `ctx.systemPrompt.context(...)` 实现静默 **右 → 左焦点同步**（强标注 `session_id` 与 `live/sandbox` 模式）；
   - 通过 `get_workbench_focus(since_seq, current_card_id)` + **脏表单保护（Dirty-Form Guard）** 实现 **左 → 右工作台自动聚焦**。
3. **物理禁文件/禁 Shell 的 `oo-m0` 专用 Preset（`cordis.patch.yml`）**
   - 宿主层不挂载任何 `tool-fs` 或 `bash`/`terminal`，确保上岗业务 `Role` 只能经 `oo-m0` MCP 操作本体论。

## 构建与测试

```bash
cd /Users/guci/work/openontology_v2/plugins/dsh-openontology-m0
bun build.mjs          # 从共享 Antigravity UI 源码构建 lib/client.js
node --test test/render.test.mjs
```

## 安装到本机 DSH Web Profile

```bash
dsh plugin add file:/Users/guci/work/openontology_v2/plugins/dsh-openontology-m0
```
