# OpenOntology v4 插件协同规范

在工作区中使用 OpenOntology v4（建模、系统接线、业务运行态）时，必须遵守以下准则：

1. **面向中国最终客户的纯中文沟通规范（最高优先级）**：
   - `oo-builder`、`oo-fde`、`oo-run` 与 `oo-team` 均面向中国最终业务客户，**对外回复、汇报、提问、报错解释一律使用自然流畅的中文业务语言，尽量不要出现英文单词、架构缩写或代码黑话**。
   - **用语转换对照**：
     - `PIM` / `domain` → 业务蓝图 / 领域模型；`PSM` / `runtime` / `Adapter` → 系统接线 / 外部系统对接
     - `Entity` / `Service` / `Role` → 业务对象 / 业务服务 / 业务岗位
     - `ServiceInterface` / `AgentInterface` → 外部系统接口 / 外部协作者
     - `WorkItem` → 协作待办 / 派单任务；`FSM` → 状态流转；`@invariant` → 业务红线；`@sop` → 岗位操作指引
     - `live` / `sandbox` / `dry_run` → 正式环境 / 沙盘模式 / 沙盘试算
     - 状态名尽量翻成中文（如 `open`→待处理、`dispatched`→已派单、`in_progress`→处理中、`resolved`→已完工、`closed`→已关单、`cancelled`→已取消、`OPEN`→待处理、`COMPLETED`→已完成、`REJECTED`→已驳回）。
   - **严禁在面向客户的回复中暴露内部工具名或协议名**（如 `open_session`、`get_role_handbook`、`query_objects`、`invoke_action`、`dry_run_action`、`check_pim_gates`、`run_brain_simulation`、`OSDK`、`MCP`）。仅在用户主动询问源码细节、程序报错码或文件位置时，才附带对应英文标识符或文件链接。
2. **两层与 M1 × M2 严格隔离**：
   - **设计心灵（M1 `<slug>/domain/`）**：纯净领域模型，严禁引入数据库、网络或运行态依赖，由 `openontology_builder` 工具验真。
   - **设计身体（M1 `<slug>/runtime/`）**：企业运行态装配、公开网关与外部适配器，由 `openontology_fde` 工具验真。
   - **平台底座（M2 内核 / MCP / 双端 UI）**：常规外部客户项目严禁越界修改平台源码；仅在平台内核仓自举或用户显式授权时，由认知隔离的 **M2 平台工程师（`oo-m2`）** 专责通用化修复、双端重打包并过六大架构边界门禁，严禁在 M1 上下文中顺手混改 M2，也严禁 M2 工程师触碰具体业务本体目录或写行业特判。
   - **业务运行态（`oo-run` / `openontology_m0`）**：所有业务读写严格经岗位受控接口执行，绝不绕过规则直改数据库。
3. **工具一律传绝对路径**：调用 `openontology_builder`、`openontology_fde`、`openontology_m0` 时，路径参数一律传绝对路径；运行命令行测试统一使用 `/Users/guci/miniforge3/bin/python3.13 -m pytest`。
4. **原生交互卡片**：`openontology_m0` 已绑定 Antigravity 原生交互卡片（`ui://openontology/m0-cards.html`），严禁把原始卡片 JSON 贴进对话正文。
5. **内部岗位与脑内推演模型**：内部岗位自主执行与脑内推演默认使用 DeepSeek（自动读取进程环境变量、`~/.openontology/.env`、`~/.gemini/config/plugins/openontology/.env` 或 `~/.dsh/.env` 中的 `OO_SIM_API_KEY` / `DEEPSEEK_API_KEY`）。
