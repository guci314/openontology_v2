---
name: feishu-app-ego-setup
description: "使用 ego-browser（v2.2.1 `ego-browser nodejs`）自动化创建和配置飞书企业自建应用（支持 Webhook 回调与 WebSocket 长连接双模式）：建应用、加机器人能力、开通权限、事件与回调订阅、版本发布、管理后台可用范围（防 230013）、安全提取凭证落盘 `.env` 与 4 层真机 API 验真。"
whenToUse: "当 AI-FDE 或用户需要为真实飞书通道（如 OpenOntology v2 的 FeishuOpenApiOrganAdapter / 飞书审批卡片 / 飞书机器人）创建新飞书企业自建应用、补齐权限、配置事件/卡片回调、设置可用范围或排查飞书收发异常时使用。"
user-invocable: true
---

# 飞书企业自建应用自动化创建与配置（`ego-browser` 驱动）

> **背景事实**：飞书开放平台**没有**创建应用 / 开通权限 / 配置事件订阅与回调 / 设置可用范围的公开管理面 OpenAPI，这些配置必须经由已登录的浏览器在开发者后台（`open.feishu.cn/app`）与管理后台（`{tenant}.feishu.cn/admin/appCenter/manage`）完成。
>
> 本技能整合了本机实测验证的飞书开放平台与管理后台自动化经验（源自 Hermes `o2c` profile `feishu-lark.md` + `ego-browser/site-recipes.md` 以及 `feishu-console-automation`），并已统一升级对齐本机当前安装的 **`ego-browser` v2.2.1**（`ego-browser nodejs`）API。

---

## 〇、前置检查与 `ego-browser` 运行纪律

1. **先确认浏览器通道与最新 API**：
   ```bash
   command -v ego-browser            # 本机路径：~/.local/bin/ego-browser
   ego-browser skill                 # 核对当前安装版本的完整 API 指南（末尾含 [ego-browser:skill] end of guide）
   ```
   配套的通用浏览器技能 `ego-browser` 已由 DSH 自动加载（`~/.agents/skills/ego-browser`）。
2. **`ego-browser` v2.2.1 硬规则（严禁混用旧版 API）**：
   - 使用 **`const task = await taskSpace("feishu-app-setup")`** 与 **`const page = task.page("p1")`**（新开页面用 `await task.newPage()`；**不要**写已废弃的 `useOrCreateTaskSpace` / `completeTaskSpace`）。
   - **所有时间参数单位都是毫秒（ms）**（例如 `await page.waitForTimeout(3000)`，不是秒）。
   - **每轮 `ego-browser nodejs` 都是全新 Node.js ESM 进程**：TaskSpace、标签页和 Page 标签跨轮保留，JS 变量不保留；记住 `task.spaceId` 后，后续轮次用 `await taskSpace(<spaceId>)` 恢复，**禁止新建第二个 TaskSpace 来绕开卡住的页面**。
   - **脚本输出在 `stderr` 而非 `stdout`**：不要依赖 `$(ego-browser nodejs ...)` 命令替换抓数据；需要回传或落盘结果时，在脚本内用 `const fs = await import("node:fs/promises")` 写**绝对路径**文件（脚本不继承 shell `cwd` 与 `process.env`）。
   - **需要人工登录 / 扫码 / 二次验证 / 管理员审批时**：调用 **`await task.handOff()`**，停下清楚告知用户要做什么；等用户确认后再恢复，严禁静默抢回控制权。
   - **任务彻底完成后的最后一轮**：调用 **`await task.finish({ keep: [] })`** 释放 TaskSpace，不要在中间轮次调用（`finish` 不可逆）。

### 先选定接入路线（两种订阅方式互斥）

| 模式 | 适用场景 | 事件/回调订阅方式 | 关键前提 |
|---|---|---|---|
| **A. Webhook 模式** | 有公网回调端点（如 Cloudflare Tunnel / 公网服务器），或需要**交互卡片按钮回调**（如 `FeishuOpenApiOrganAdapter.handle_callback` 处理 `card.action.trigger`） | **将事件发送至开发者服务器** | **先部署并上线公网端点，再保存请求地址**；端点必须把 `url_verification` 排在验签之前（若配 Encrypt Key 则先解密再识 challenge） |
| **B. WebSocket 长连接模式** | 本地无公网地址，走官方 `lark-oapi` WS 长连接 | **使用长连接接收事件** | **一个飞书应用只能挂一条长连接**——切勿复用其它 Agent / Hermes profile 正在使用的 `FEISHU_APP_ID`，否则会互相踢线串台 |

---

## 一、端到端控制台配置流程（7 步）

### Step 1：创建企业自建应用
- 打开 `https://open.feishu.cn/app`。
- 点击 **「创建企业自建应用」**（⚠️ **切勿**误点页面顶部的「创建飞书**智能体**应用」横幅，那是另一种应用类型）。
- 填写应用名称与描述并提交，记录 URL 中的 **`APP_ID`**（形如 `cli_xxxxxxxxxxxxxxxx`）。
- 如需图标：在 `综合信息 → 应用图标 → 编辑` 中直接对隐藏 `<input type="file">` 调用 `await page.setInputFiles('input[type="file"]', ['/abs/path/icon.png'])`（JPEG/PNG/SVG/BMP，≤2MB，≥240×240px）。

### Step 2：添加机器人能力
- 进入应用详情后，经左侧菜单进入 **「添加应用能力」**（或 `/app/{APP_ID}/capability`）→ 找到 **「机器人」** → 点击 **「添加」**。

### Step 3：开通必需权限（含实测搜索框写法）
- **不要迷信直达 `/app/{APP_ID}/permission`**：该深链接经常只渲染左侧外壳（`innerText` 仅几百字符）。稳妥做法是先停在 `/app/{APP_ID}`，点击左侧菜单 **「权限管理」**（或查祖先 `<a href>` 后 `goto`），等待页面渲染完成。
- 也可以尝试带预填查询参数打开 `/app/{APP_ID}/auth?q=im:message,im:message:send_as_bot,im:message.p2p_msg:readonly,im:message.group_at_msg:readonly,im:chat:readonly,im:resource,cardkit:card:read,cardkit:card:write&op_from=openapi&token_type=tenant`，再勾选并点击「确认开通权限」。
- **常用权限清单**（按实际需求开通，新建应用默认仅有 1 条，远不够用）：
  - `im:message` — 读写单聊/群聊消息
  - `im:message:send_as_bot` — 以应用身份发消息（发交互审批卡片/通知必开）
  - `im:message.p2p_msg:readonly` — 接收用户发给机器人的单聊消息（缺此项私聊零事件）
  - `im:message.group_at_msg:readonly` — 接收群聊 `@` 消息
  - `im:chat:readonly` — 获取群组信息
  - `im:resource` — 读取/上传图片和文件资源
  - `cardkit:card:write` / `cardkit:card:read` — 创建/更新/读取交互卡片与流式卡片（交互审批/打字机卡片必开）
- **抽屉搜索框的 `ud__native-input` 硬坑**：`page.fill()` 对飞书权限抽屉里的搜索框**无效**（受控组件不触发过滤，结果恒为 `row-not-found`）。**必须用真实键盘输入**：
  ```js
  // 在 ego-browser nodejs 脚本内逐条开通权限
  await page.click('input[placeholder*="im:chat:read"]');
  await page.keyboard.press("Meta+A");
  await page.keyboard.press("Backspace");
  await page.keyboard.type("im:message.p2p_msg:readonly", { delay: 25 });
  await page.keyboard.press("Enter");
  await page.waitForTimeout(3000);
  await page.evaluate(() => {
    const cbs = [...document.querySelectorAll('input[type="checkbox"]')].filter((c) => c.offsetParent);
    if (cbs.length) cbs[cbs.length - 1].click(); // 虚拟化列表单条命中时取最后一个可见 checkbox
  });
  await page.evaluate(() => {
    const btn = [...document.querySelectorAll("button")].find(
      (x) => (x.innerText || "").trim() === "确认开通权限"
    );
    if (btn && !btn.disabled) btn.click();
  });
  ```
- **精确核对权限名**：搜 `im:chat` 往往会先命中 `im:chat.access_event.bot_p2p_chat:read` 而不是目标权限；开通后重新读取权限页 `document.body.innerText`，用正则 `/im:[a-z0-9_.:]+|cardkit:[a-z0-9_.:]+/g` 核对目标 scope 已进入「已开通」列表。

### Step 4：配置事件与回调（顺序不可反！）
- 进入左侧菜单 **「事件与回调」**（`/app/{APP_ID}/event`）。
- **硬依赖：必须先配置并保存「订阅方式」**；否则下方的「添加事件 / 添加回调」按钮呈 `disabled` 状态，怎么点都不会生效。
- **模式 A（Webhook 回调）**：
  1. 「订阅方式」右侧的编辑入口是**铅笔图标**（`data-icon="EditOutlined"`），不是下拉框。
  2. 选择 **「将事件发送至开发者服务器」**，填入已在线的公网请求地址并保存（飞书会立刻发 `url_verification` challenge；失败时先检查服务是否按「先解密 → 再识别 `url_verification` 回 `{"challenge": ...}` → 再验签」实现）。
  3. 点击 **「添加事件」** → 搜索并勾选所需事件（如 `im.message.receive_v1`）；若使用交互审批卡片按钮，切到 **「回调配置」** 标签 → 配置回调订阅方式（同样选发送至开发者服务器并填入卡片回调端点）→ 添加回调 **`card.action.trigger`**。
  4. 切到 **「加密策略」** 标签：获取 `Verification Token`，按需设置自己生成的 `Encrypt Key`（自己填比事后点眼睛抄更安全）。
- **模式 B（WebSocket 长连接）**：
  1. 编辑「订阅方式」→ 选择 **「使用长连接接收事件」** → 保存。
  2. 点击 **「添加事件」** → 切「应用身份」tab → 搜索 `receive` → 勾选 `im.message.receive_v1` → 添加；若弹出「推荐开通以下权限」弹窗，点 **「确认开通权限」**。

### Step 5：发布版本（每次改权限/事件/回调后必做）
- 进入 **「版本管理与发布」** → 点击 **「创建版本」**（`/app/{APP_ID}/version/create`）。
- ⚠️ **表单输入框自带默认值**（直接输入会变成 `1.0.01.0.0` 追加拼接）。填写版本号和更新说明前，必须先全选清空或通过 native value setter 覆盖并派发 `input` / `change` 事件：
  ```js
  const setV = (el, v) => {
    const proto = el.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, "value").set.call(el, v);
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
  };
  ```
- 保存 → 确认发布（企业自建应用通常免审或由管理员审批；需要管理员确认时 `await task.handOff()`）。
- **唯一成功判据**：刷新页面后，页头状态变为 **「当前修改均已发布」**（不要以弹窗消失或点击无报错作为成功证据）。

### Step 6：在管理后台设置可用范围（关键！防静默 `230013`）
- 新建应用默认仅 `Available to some`（只有创建者可见/可用），其他人甚至部分接口调用会静默失败并报 **`230013: Bot has NO availability to this user`**。
- 该项在**管理后台**（不是开发者后台）：
  1. 先访问 `https://www.feishu.cn/admin`（会自动重定向到 `https://{tenant}.feishu.cn/admin/...`），再进入 `https://{tenant}.feishu.cn/admin/appCenter/manage`。
  2. 若页面被新手引导遮罩 `div.auc__admin-onboarding-mask`（z-index 1001）挡住点击，依次点完 **`Next` → `Next` → `Got It`** 消掉遮罩。
  3. 搜索应用名或 `APP_ID` → 点击该行 **Configure**（配置）→ 在 **App availability（可用范围） → Allowed members** 行点击 **Configure** → 选 **All members（全部成员）**（或按用户要求选指定成员）→ **Confirm**。

### Step 7：提取凭证并安全落盘 `.env`（严禁泄露明文密钥）
- 回到开发者后台 **「凭证与基础信息」**，读取 `App ID`（`cli_...`）。
- **读取 `App Secret` 的两条铁律**：
  1. **同一排操作图标顺序不可盲猜**（实测 Encrypt Key 为 `重置 · 编辑`，Verification Token 为 `显示 · 重置 · 编辑`，App Secret 为 `复制 · 眼睛 · 重置`）。点击任何眼睛/显示图标前，**必须先 `hover` 读取 tooltip 文字**，确认是「显示/查看」而非「重置」，防止毁掉凭证！
  2. 点击眼睛后，`App Secret`（32 位字母数字）渲染在 `<span>` 文本中而非 `<input>`，且不要依赖系统剪贴板 `pbpaste`；在 `page.evaluate()` 中直接提取：
     ```js
     [...document.querySelectorAll("span")]
       .map((s) => (s.innerText || "").trim())
       .find((t) => t.length === 32 && /^[A-Za-z0-9]+$/.test(t));
     ```
- **安全落盘（零明文回显）**：
  - **严禁**把 `FEISHU_APP_SECRET` / `FEISHU_ENCRYPT_KEY` / `FEISHU_VERIFICATION_TOKEN` 原文打印到 `console.log`、终端输出或对话中，也严禁提交进 Git。
  - 在同一段 `ego-browser nodejs` 脚本内用 `await import("node:fs/promises")` 直接写入当前项目本地 `.env`（例如 `<当前业务工作区>/.env`），权限设为 `0o600`，并确认 `.gitignore` 已忽略 `.env`：
    ```dotenv
    FEISHU_APP_ID=cli_xxxxxxxxxxxxxxxx
    FEISHU_APP_SECRET=<32位密钥>
    # 若走审批卡片推人，填入真实审批人 open_id（ou_...）
    FEISHU_APPROVER_OPEN_ID=ou_xxxxxxxxxxxxxxxx
    # Webhook 模式按需补充：
    # FEISHU_VERIFICATION_TOKEN=...
    # FEISHU_ENCRYPT_KEY=...
    # 若本机挂有 HTTP/HTTPS 代理，防止发消息报 SSL UNEXPECTED_EOF_WHILE_READING：
    # NO_PROXY=localhost,127.0.0.1,open.feishu.cn,msg-frontier.feishu.cn,*.feishu.cn
    ```
  - 对话汇报只报：**是否写入成功、`.env` 绝对路径、脱敏后的 `APP_ID` 与字符长度核验**。

---

## 二、飞书重度 SPA 排障速查（实测踩坑）

1. **点击没反应 → 第一时间查 `document.elementFromPoint(cx, cy)`**：
   - 返回的不是目标按钮 = 被遮罩/残留 modal 盖住了（如管理后台的 `div.auc__admin-onboarding-mask` 或误点弹出的确认框）。
   - 关残留弹窗用 `Escape` 或点 **「取消」**，**绝不要**点弹窗上的「确认」来关掉它。
2. **区分 `disabled` 的三种含义**：
   - 前置未满足（如未先保存「订阅方式」导致「添加事件」灰）→ 先完成前置步骤；
   - 已是完成态（已开通权限的 checkbox 变灰）→ 无需重复勾；
   - 老应用全部权限/事件 checkbox 均 `disabled: true` → 果断新建应用，别在坏掉的老应用上耗时间。
3. **页面周期性挂死（`evaluate` 超时）**：
   - 执行 `await page.cdp("Page.reload", {})` + `await page.waitForTimeout(9000)` 自愈；**绝不要关闭最后一个标签页**（会直接销毁整个 TaskSpace）。
4. **按钮不在 `<button>` 里 / 侧边栏点不动**：
   - 飞书控制台很多操作按钮是 `<a>`/`<span>`/`<div>`，按精确 `innerText` 查叶子节点；若元素祖先链带 `<a href>` 且点击无响应，直接 `await page.goto(absHref)` 导航。
5. **`scrollIntoView` 无效**：
   - 用 `await page.mouse.wheel(0, 600)` 或在 `page.evaluate()` 里滚真正 `overflowY: auto|scroll` 且 `scrollHeight > clientHeight + 20` 的容器。
6. **截图超时时的替代「看页」方式**：
   - 只扫描 `div,span` 叶子节点（**绝不对 `*` 循环调 `getBoundingClientRect()`**，几千个节点会强制重排把渲染进程卡死），输出 `text@x,y` 几何摘要；每次点击前**实时重算中心点** `(left + width/2, top + height/2)`，别复用缓存坐标。
7. **Webhook 端点常见报错 `Challenge code没有返回`**：
   - 飞书官方文档规定：`url_verification` **不带签名头、不走签名校验**，必须排在验签逻辑之前；若配置了 `Encrypt Key`，challenge 请求体也是密文，顺序必须是：**解密 → 识别 `url_verification` 回 `{"challenge": ...}` → 验签 → 按 `message_id` 去重**。

---

## 三、4 层真机 API 验真（不轻信控制台徽章）

配置完毕后，从本地 `.env` 读取凭证执行只读/最小写验真（不打印密钥原文）：

```bash
set -a && source "<当前业务工作区>/.env" && set +a
export NO_PROXY="${NO_PROXY:+$NO_PROXY,}open.feishu.cn,msg-frontier.feishu.cn,.feishu.cn"

# 1. 凭证有效（期望 code=0）
TOKEN=$(curl -s -X POST 'https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal' \
  -H 'Content-Type: application/json' \
  -d "{\"app_id\":\"$FEISHU_APP_ID\",\"app_secret\":\"$FEISHU_APP_SECRET\"}" \
  | python3 -c "import sys,json; d=json.load(sys.stdin); assert d.get('code')==0, d; print(d['tenant_access_token'])")

# 2. 机器人信息与群会话权限（期望 code=0）
curl -s 'https://open.feishu.cn/open-apis/bot/v3/info' -H "Authorization: Bearer $TOKEN"
curl -s 'https://open.feishu.cn/open-apis/im/v1/chats?page_size=10' -H "Authorization: Bearer $TOKEN"

# 3. 交互卡片权限实测（验证 cardkit:card:write 真的生效，期望 code=0 且返回 card_id）
curl -s -X POST 'https://open.feishu.cn/open-apis/cardkit/v1/cards' \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"type":"card_json","data":"{\"schema\":\"2.0\",\"body\":{\"elements\":[]}}"}'
```

- **第 4 层（向真实用户发一条验证消息/卡片）**：
  - 使用真实用户的 `open_id`（`ou_...`）发送测试消息；**严禁拿机器人自己的 `open_id` 自测**（那会返回 `230001 this operation to bots is currently not supported`，不是可用范围错）。
  - 若返回 **`230013`** → 回到 Step 6 检查管理后台可用范围是否已设为 `All members` 并确认保存。
  - 若返回 **`230002`** → 机器人不在目标 `chat_id` 群里（换私聊或先把机器人拉进群）。
  - 若发消息报 `SSL: UNEXPECTED_EOF_WHILE_READING` → 检查本地代理，确保 `NO_PROXY` 包含 `open.feishu.cn,msg-frontier.feishu.cn,*.feishu.cn`。
  - Webhook 回调排查首选：开发者后台 → **日志检索 → 事件日志检索**（`/app/{APP_ID}/logs`），直接看飞书推没推、返回码和耗时。

---

## 四、交接给 OpenOntology v2 AI-FDE Runtime

完成飞书应用创建、配置与 `.env` 落盘后：
1. 在当前业务工作区 `runtime/` 装配模块中将真实凭证接入对应的 `OrganAdapter`（可参考框架仓 `examples/retail_o2c/runtime/feishu_organ.py` 的 `FeishuOpenApiOrganAdapter` 模式），**严禁把密钥硬编码进源码**；
2. 保持离线沙盘与自动化单元测试始终使用确定性 fake transport（零真实外网请求）；
3. 走完 `mcp__oo-fde__verify_wiring` / `mcp__oo-fde__verify_push_flow` / `mcp__oo-fde__inspect_ledger` 门禁后再汇报上线就绪。
