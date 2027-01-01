"""本地 A2A → Antigravity 自动唤醒桥接服务（零明文令牌入链 · 安全本地凭证保险库）。

工作原理：
1. 监听本机 HTTP 端口（默认 ``127.0.0.1:18890``），接收 OpenOntology ``A2ARolePushAdapter``
   发来的标准 A2A JSON-RPC 2.0 ``tasks/send`` 派单请求（遵循安全不变量 R5：A2A 链路中
   不含任何明文 ``access_token``）；
2. 根据请求 ``metadata.openontology.binding_id``（或 ``lease_id``）从本机 ``chmod 600``
   凭证保险库（默认 ``~/.openontology/a2a_bridge/leases.json``）查出该岗位槽位的短期
   ``RoleLease`` 令牌与宿主 OSDK 地址，并写入独立 ``chmod 600`` 环境变量文件
   （``~/.openontology/a2a_bridge/env/<binding_id>.env``）——确保明文令牌既不走 A2A
   网络报文，也不写入 Antigravity 对话记录原文；
3. 调用本机 Antigravity 语言服务 ``ConversationService/CreateConversation``，自动拉起一个
   全新的独立 Antigravity 对话会话，注入纯业务黑盒评测指引与凭证环境文件路径，立即在
   <300ms 内向 OpenOntology 返回标准 A2A ``working`` 回执，不阻塞工作台；
4. 被拉起的独立 Antigravity 会话加载专属环境文件后，通过宿主 ``openontology.serve`` 的
   ``/osdk/*``（或 ``/mcp``）以受控 ``RoleLease`` Bearer 身份认领待办、登记缺陷、上传
   现场截图并提交结构化裁决回执；全部视角收齐后内核汇合栅栏自动唤醒盲区质询官。
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Mapping
import urllib.error
import urllib.request

DEFAULT_VAULT_PATH = Path.home() / ".openontology" / "a2a_bridge" / "leases.json"
DEFAULT_ENV_DIR = Path.home() / ".openontology" / "a2a_bridge" / "env"

_SAFE_ID_RE = re.compile(r"[^a-zA-Z0-9_.-]+")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sanitize_id(raw: str) -> str:
    cleaned = _SAFE_ID_RE.sub("_", str(raw or "").strip()).strip("_")
    return cleaned[:96] or "lease"


def _chmod_600(path: Path) -> None:
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _chmod_700(path: Path) -> None:
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass


class LocalLeaseVault:
    """本机受限权限（0600）短期租约保险库：隔离 A2A 报文与明文 RoleLease 令牌。"""

    def __init__(self, vault_path: str | Path = DEFAULT_VAULT_PATH, env_dir: str | Path | None = None) -> None:
        self.vault_path = Path(vault_path).expanduser().resolve()
        self.env_dir = Path(env_dir).expanduser().resolve() if env_dir else (self.vault_path.parent / "env")
        self._lock = threading.RLock()
        self.vault_path.parent.mkdir(parents=True, exist_ok=True)
        _chmod_700(self.vault_path.parent)
        self.env_dir.mkdir(parents=True, exist_ok=True)
        _chmod_700(self.env_dir)

    def _load(self) -> dict[str, dict[str, Any]]:
        if not self.vault_path.is_file():
            return {}
        try:
            data = json.loads(self.vault_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {str(k): dict(v) for k, v in data.items() if isinstance(v, dict)}
        except Exception:
            pass
        return {}

    def _save(self, records: Mapping[str, Mapping[str, Any]]) -> None:
        tmp = self.vault_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(dict(records), ensure_ascii=False, indent=2), encoding="utf-8")
        _chmod_600(tmp)
        tmp.replace(self.vault_path)
        _chmod_600(self.vault_path)

    def register(
        self,
        *,
        binding_id: str,
        access_token: str,
        osdk_base_url: str,
        lease_id: str = "",
        role_name: str = "",
        display_name: str = "",
        rls_tags: Mapping[str, Any] | None = None,
        model: str = "flash",
    ) -> dict[str, Any]:
        """登记一条租约令牌至本机保险库，并写出独立 0600 环境变量文件。"""
        bid = str(binding_id or "").strip()
        tok = str(access_token or "").strip()
        base = str(osdk_base_url or "").strip().rstrip("/")
        if base.endswith("/mcp"):
            base = base[:-4]
        if not bid or not tok or not base:
            raise ValueError("binding_id、access_token、osdk_base_url 均为必填项")

        env_file = self.env_dir / f"{_sanitize_id(bid)}.env"
        # Shell-safe single-quoted exports so spawned Antigravity agent sources without pasting raw tokens into chat
        def _sq(v: str) -> str:
            return "'" + v.replace("'", "'\"'\"'") + "'"

        env_lines = [
            "# OpenOntology scoped RoleLease environment (chmod 600, auto-generated)",
            f"export OO_OSDK_BASE_URL={_sq(base)}",
            f"export OO_OSDK_MCP_URL={_sq(base + '/mcp')}",
            f"export OO_ROLE_TOKEN={_sq(tok)}",
            f"export OO_BINDING_ID={_sq(bid)}",
            f"export OO_LEASE_ID={_sq(str(lease_id or ''))}",
        ]
        env_tmp = env_file.with_suffix(".tmp")
        env_tmp.write_text("\n".join(env_lines) + "\n", encoding="utf-8")
        _chmod_600(env_tmp)
        env_tmp.replace(env_file)
        _chmod_600(env_file)

        entry = {
            "binding_id": bid,
            "lease_id": str(lease_id or "").strip(),
            "access_token": tok,
            "osdk_base_url": base,
            "role_name": str(role_name or "").strip(),
            "display_name": str(display_name or "").strip(),
            "rls_tags": dict(rls_tags or {}),
            "model": str(model or "flash").strip() or "flash",
            "env_file": str(env_file),
            "updated_at": _utc_now(),
        }
        with self._lock:
            recs = self._load()
            recs[bid] = entry
            self._save(recs)
        return {k: v for k, v in entry.items() if k != "access_token"}

    def lookup(self, *, binding_id: str = "", lease_id: str = "") -> dict[str, Any] | None:
        with self._lock:
            recs = self._load()
        bid = str(binding_id or "").strip()
        if bid and bid in recs:
            return dict(recs[bid])
        lid = str(lease_id or "").strip()
        if lid:
            for rec in recs.values():
                if str(rec.get("lease_id") or "") == lid:
                    return dict(rec)
        return None

    def list_safe(self) -> list[dict[str, Any]]:
        with self._lock:
            recs = self._load()
        return [{k: v for k, v in r.items() if k != "access_token"} for r in recs.values()]


_PERSPECTIVE_GUIDANCE: dict[str, str] = {
    "biz": (
        "**业务流程与闭环视角（严格黑盒）**：重点验证核心业务单据流转、正反向流程（建单/驳回/撤销/退货/结算）、"
        "账实守恒、KPI 派生指标数值一致性与跨主体清算闭环，严禁读源码。"
    ),
    "ux": (
        "**交互体验与视觉呈现视角（严格黑盒）**：重点验证桌面/平板/手机多视口与浅色/深色双主题下的排版、按钮可点性、"
        "表格/弹窗截断、中文化纯净度（零英文代码词泄漏）、空态引导与交互反馈，严禁读源码。"
    ),
    "authz": (
        "**权限隔离与合规安全视角（严格黑盒合规 QA）**：以合规质量验证视角核验岗位越权拦截、数据范围隔离（RLS）、"
        "公开窗口防私密数据泄露、异常输入健壮性与状态机非法跳转拦截，严禁读源码。"
    ),
    "chaos": (
        "**并发压测与崩溃恢复视角（严格黑盒）**：重点核验重复提交幂等性、边界值/空值/极端输入健壮性、刷新/重入后"
        "状态一致性与异常恢复能力，严禁读源码。"
    ),
    "arch": (
        "**架构边界与契约一致性视角（严格只读白盒审计）**：允许只读审阅仓库源码与测试，核验 M1×M2 认知隔离、"
        "零行业硬编码、双端打包一致性、文档/接口契约一致与六大架构边界门禁，严禁修改任何文件。"
    ),
}


def build_antigravity_evaluator_prompt(
    *,
    task_id: str,
    summary: str,
    work_item: Mapping[str, Any],
    env_file: str,
    osdk_base_url: str,
    role_name: str,
    display_name: str,
) -> str:
    """构造注入给独立 Antigravity 视角评委会话的评测提示词（绝不含明文 Bearer 令牌）。"""
    payload = work_item.get("payload") if isinstance(work_item.get("payload"), Mapping) else {}
    campaign_id = str(payload.get("campaign_id") or work_item.get("campaign_id") or "")
    target_id = str(payload.get("target_id") or "")
    project_name = str(payload.get("project_name") or "待验收项目")
    commit_sha = str(payload.get("commit_sha") or "")
    entry_url = str(payload.get("entry_url") or "")
    perspective = str(payload.get("perspective") or work_item.get("perspective") or "general")
    perspective_label = str(payload.get("perspective_label") or f"{perspective} 专题视角")
    round_no = payload.get("round_no") or 1
    focus_guide = _PERSPECTIVE_GUIDANCE.get(
        perspective,
        "聚焦你的专属视角开展端到端真实验证，以物理复现和截图为唯一依据。",
    )
    boundary_rule = (
        "你属于只读白盒架构审计视角：可只读查阅仓库源码与契约测试，但**严禁修改仓库代码，严禁窥探其他 4 位评委结论**。"
        if perspective == "arch"
        else "你属于严格黑盒视角：**严禁读仓库源码、严禁窥探其他评委**，只能从实测入口和受控 OSDK 接口开展验证。"
    )

    return f"""你是通过 OpenOntology 短期岗位租约正式进驻「多视角并发软件验收委员会」的独立评委（{display_name or perspective_label}）。

### 本次接单任务
- **待办编号**：`{task_id}`
- **验收战役 / 轮次**：`{campaign_id}`（第 {round_no} 轮）
- **待验收项目与版本**：`{project_name}`（版本档案 `{target_id}`，代码版本 `{commit_sha or '未指定'}`）
- **实测访问入口**：{entry_url or '（未提供网址，请依据任务摘要与只读查询核验）'}
- **你的专属视角槽位**：`{perspective}`（{perspective_label}）
- **本视角核查重点**：{focus_guide}
- **任务摘要**：{summary}

### 必须遵守的认知边界与安全纪律
1. **边界纪律**：{boundary_rule}
2. **令牌严格保密**：你的短期岗位租约令牌已保存在本机受限权限环境文件 `{env_file}` 中，**严禁在回复文本中打印或泄露 `$OO_ROLE_TOKEN` 明文**。

### 标准执行步骤（调用宿主受控 OSDK REST 接口 `{osdk_base_url}`）
每条命令前先加载你的租约凭证：`source {env_file}`，并始终携带请求头 `-H "Authorization: Bearer $OO_ROLE_TOKEN" -H "Content-Type: application/json"`。

1. **查看你的岗位指引并认领待办**：
   ```bash
   source {env_file}
   curl -sS "$OO_OSDK_BASE_URL/osdk/handbook" -H "Authorization: Bearer $OO_ROLE_TOKEN"
   curl -sS -X POST "$OO_OSDK_BASE_URL/osdk/work_items" \\
     -H "Authorization: Bearer $OO_ROLE_TOKEN" -H "Content-Type: application/json" \\
     -d '{{"op": "start", "item_id": "{task_id}"}}'
   ```
2. **执行你的 `{perspective_label}` 真实探查**：
   - 如提供了实测入口网址（{entry_url or '无'}），请结合本视角核查重点开展真实验证并留存客观复现事实。
   - **若发现真实缺陷**（P0 阻断 / P1 严重 / P2 次要建议），可调用 `POST $OO_OSDK_BASE_URL/osdk/invoke_action`（JSON 体为 `{{"action": "log_defect_ticket", "params": {{"campaign_id": "{campaign_id}", "perspective": "{perspective}", "severity": "P2", "title": "...", "repro_evidence": "..."}}}}`）；若有实拍 PNG 截图，可先 `POST $OO_OSDK_BASE_URL/osdk/upload_attachment`（JSON 体 `{{"filename": "shot.png", "content_base64": "..."}}`）获取 `attachment` 对象后再传入 `params.screenshot`。
3. **提交结构化裁决回执办结待办（必须执行）**：
   ```bash
   source {env_file}
   curl -sS -X POST "$OO_OSDK_BASE_URL/osdk/work_items" \\
     -H "Authorization: Bearer $OO_ROLE_TOKEN" -H "Content-Type: application/json" \\
     -d '{{"op": "complete", "item_id": "{task_id}", "resolution": "已完成 {perspective_label} 探查", "result_payload": {{"verdict": "PASS", "p0_count": 0, "p1_count": 0, "evidence_summary": "<填入你的真实核验证据摘要>"}}}}'
   ```
   （若发现未关闭 P0/P1 阻断缺陷，务必把 `verdict` 设为 `"FAIL"` 并如实填报 `p0_count`/`p1_count`。）

请立即开始执行，完成后用简洁中文汇报你提交的裁决结果与关键证据。
"""


def build_antigravity_auditor_prompt(
    *,
    task_id: str,
    summary: str,
    barrier: Mapping[str, Any],
    env_file: str,
    osdk_base_url: str,
    display_name: str,
) -> str:
    """构造注入给独立 Antigravity 元审计员（BlindSpotAuditor）的汇合终审提示词（零明文令牌）。"""
    group_id = str(barrier.get("group_id") or "")
    campaign_id = group_id[4:] if group_id.startswith("GRP-") else group_id
    members = barrier.get("members") if isinstance(barrier.get("members"), list) else []
    members_json = json.dumps(members, ensure_ascii=False, indent=2)

    return f"""你是通过 OpenOntology 短期岗位租约正式进驻「多视角并发软件验收委员会」的**独立只读元审计员（盲区质询官 · {display_name or 'Antigravity 元审计员'}）**。

### 汇合栅栏封口事件
- **栅栏编号**：`{group_id}`（关联验收战役 **`{campaign_id}`**）
- **封口摘要**：{summary}
- **各视角回执汇总**：
```json
{members_json}
```

### 宪法级审计纪律
1. **严格只读、独立仲裁**：严禁修改仓库源码；坚持「安全与账实守恒 > 交互体验」原则，防止任何单一视角盲区或带病放行。
2. **令牌严格保密**：短期岗位租约保存在本机受限权限文件 `{env_file}` 中，**严禁打印 `$OO_ROLE_TOKEN` 明文**。

### 标准终审步骤（调用宿主受控 OSDK REST 接口 `{osdk_base_url}`）
1. **拉取本战役全部缺陷单、修复工单与生效架构红线**：
   ```bash
   source {env_file}
   curl -sS "$OO_OSDK_BASE_URL/osdk/handbook" -H "Authorization: Bearer $OO_ROLE_TOKEN"
   curl -sS -X POST "$OO_OSDK_BASE_URL/osdk/query_objects" \\
     -H "Authorization: Bearer $OO_ROLE_TOKEN" -H "Content-Type: application/json" \\
     -d '{{"entity": "DefectTicket", "where": {{"campaign_id": "{campaign_id}"}}}}'
   curl -sS -X POST "$OO_OSDK_BASE_URL/osdk/query_objects" \\
     -H "Authorization: Bearer $OO_ROLE_TOKEN" -H "Content-Type: application/json" \\
     -d '{{"entity": "RemediationWorkItem"}}'
   curl -sS -X POST "$OO_OSDK_BASE_URL/osdk/query_objects" \\
     -H "Authorization: Bearer $OO_ROLE_TOKEN" -H "Content-Type: application/json" \\
     -d '{{"entity": "ArchitectureInvariant", "where": {{"status": "ACTIVE"}}}}'
   ```
2. **交叉核验关键证据、实拍截图与修复工单架构合规性**：
   - 如缺陷单附带 `screenshot.attachment_id`，可调用 `POST $OO_OSDK_BASE_URL/osdk/inspect_attachment`（`{{"attachment_id": "ATT-...", "supports_vision": true}}`）亲验截图，交叉去重并排查盲区。
   - **架构合规复核闸门（硬红线）**：若本版本存在已办结的 `RemediationWorkItem` 且其触及核心架构模块（`arch_review_status == "PENDING"` 或 `touched_modules` 命中核心模块）或声明修改了既有测试断言（`result_payload.modified_existing_assertions == true`），必须逐条对照 `ArchitectureInvariant` 核验后显式执行：
     - 合规无边界削弱 → `POST $OO_OSDK_BASE_URL/osdk/invoke_action` 调用 `approve_remediation_architecture`（`{{"item_id": "FIX-...", "note": "<审查依据>"}}`）；
     - 存在架构腐化或静默放宽安全断言 → 调用 `reject_remediation_architecture`（`{{"item_id": "FIX-...", "reason": "<驳回依据>"}}`）并否决本轮放行！
3. **签发唯一生效终审裁决（二选一，必须执行）**：
   - 若存在任意未关闭 P0/P1 阻断缺陷、或证据不足/存在高危盲区 → 调用 **`AcceptanceCampaign.veto_backfill`** 否决退回补洞：
     ```bash
     source {env_file}
     curl -sS -X POST "$OO_OSDK_BASE_URL/osdk/invoke_action" \\
       -H "Authorization: Bearer $OO_ROLE_TOKEN" -H "Content-Type: application/json" \\
       -d '{{"action": "AcceptanceCampaign.veto_backfill", "params": {{"campaign_id": "{campaign_id}", "summary": "<写明阻塞项、盲区与整改要求>"}}}}'
     ```
   - 若全部视角达标、零未关闭 P0/P1 阻断缺陷且无高危盲区 → 可按需对已核实的 P2 非阻断缺陷调用 `DefectTicket.waive_non_blocker`，再调用 **`AcceptanceCampaign.sign_off`** 终审签字放行：
     ```bash
     source {env_file}
     curl -sS -X POST "$OO_OSDK_BASE_URL/osdk/invoke_action" \\
       -H "Authorization: Bearer $OO_ROLE_TOKEN" -H "Content-Type: application/json" \\
       -d '{{"action": "AcceptanceCampaign.sign_off", "params": {{"campaign_id": "{campaign_id}", "summary": "<汇总全视角核验结论与放行依据>"}}}}'
     ```

请立即开展独立终审并提交唯一裁决，完成后用简洁中文汇报裁决结果。
"""


def build_antigravity_m2_fixer_prompt(
    *,
    task_id: str,
    summary: str,
    work_item: Mapping[str, Any],
    env_file: str,
    osdk_base_url: str,
    display_name: str,
) -> str:
    """构造注入给独立 Antigravity M2 修复工程师（PlatformFixEngineer）的修复派单提示词（零明文令牌）。"""
    payload = work_item.get("payload") if isinstance(work_item.get("payload"), Mapping) else {}
    campaign_id = str(payload.get("campaign_id") or work_item.get("campaign_id") or "")
    target_id = str(payload.get("target_id") or work_item.get("target_id") or "")
    project_name = str(payload.get("project_name") or "OpenOntology 平台")
    fix_scope = str(payload.get("fix_scope") or work_item.get("fix_scope") or "m2_platform")
    defects = payload.get("defects") if isinstance(payload.get("defects"), list) else []
    defects_json = json.dumps(defects, ensure_ascii=False, indent=2)
    arch_ctx = payload.get("architecture_context") if isinstance(payload.get("architecture_context"), Mapping) else {}
    req_docs = arch_ctx.get("required_docs") if isinstance(arch_ctx.get("required_docs"), list) else ["docs/architecture.md"]
    arch_modules = arch_ctx.get("modules") if isinstance(arch_ctx.get("modules"), list) else []
    arch_invariants = arch_ctx.get("invariants") if isinstance(arch_ctx.get("invariants"), list) else []

    arch_lines: list[str] = [f"- **改代码前必读文档**：`{'`、`'.join(str(d) for d in req_docs if d)}` 与 `/Users/guci/.gemini/config/plugins/openontology/skills/oo-m2/SKILL.md`"]
    if arch_modules:
        arch_lines.append("- **管辖架构模块与分层边界**：")
        for m in arch_modules:
            if not isinstance(m, Mapping):
                continue
            mid = m.get("module_id", "")
            mname = m.get("module_name", "")
            layer = m.get("layer", "")
            paths = m.get("owned_paths", "")
            forbid = m.get("forbidden_deps", "") or "无特殊附加禁用"
            ceil_txt = f"，单文件上限 <= {m.get('line_ceiling')} 行" if m.get("line_ceiling") else ""
            rev_txt = "【需元审计员架构复核】" if m.get("requires_arch_review") else "【常规变更】"
            arch_lines.append(f"  - `{mid}`（{mname} · {layer} {rev_txt}）：路径 `{paths}`；禁用依赖 `{forbid}`{ceil_txt}")
    if arch_invariants:
        arch_lines.append("- **不可违背的生效架构红线**：")
        for inv in arch_invariants:
            if not isinstance(inv, Mapping):
                continue
            arch_lines.append(
                f"  - `{inv.get('invariant_id', '')}`（{inv.get('title', '')} · {inv.get('severity', 'HARD')}）：{inv.get('rule_statement', '')}"
                + (f"（门禁：`{inv.get('gate_test_ref')}`）" if inv.get("gate_test_ref") else "")
            )
    arch_block = "\n".join(arch_lines)

    return f"""你是通过 OpenOntology 短期岗位租约正式进驻「多视角并发软件验收委员会」的**{display_name or 'Antigravity M2 底座修复工程师'}**。

### 本次接单的缺陷修复工单
- **修复派单编号**：`{task_id}`
- **关联版本 / 战役**：`{project_name}`（`{target_id}` / `{campaign_id}`）
- **责任分层**：`{fix_scope}`
- **工单摘要**：{summary}
- **待修复缺陷清单**：
```json
{defects_json}
```

### 必须遵守的系统架构边界与红线（来自本体论治理基线）
{arch_block}

### 必须严守的 M2 底座工程纪律
1. **先读企业长期记忆与架构规范再动代码（仓库 `docs/` 已全量同步入库，零本地文件也完整可读）**：动手修改任何源码前，先调用 `GET $OO_OSDK_BASE_URL/osdk/handbook` 查看本岗位必读规范与历史反面判例，并通过 `POST $OO_OSDK_BASE_URL/osdk/memory/list_docs`、`POST $OO_OSDK_BASE_URL/osdk/memory/read_doc`（如 `"arch-constitution"`、`"m2-qa-dual-session-playbook"`、`"m2-remediation-playbook"`、`"agent-engineering-manual"`、`"rfc-0010-fractal-world-instance"`、`"rfc-0013-neuro-symbolic-org"`、`"rfc-0014-enterprise-dual-memory"`）与 `POST $OO_OSDK_BASE_URL/osdk/memory/search_cases` 核阅完整架构宪法、相关 RFC 与避坑判例；同机环境同时参考 `docs/architecture.md` 与 `/Users/guci/.gemini/config/plugins/openontology/skills/oo-m2/SKILL.md`，严守 M1×M2 认知隔离、零行业硬编码、双端打包（Antigravity `m0_cards_app.html` + DSH `client.js`）与六大架构边界门禁（`tests/test_architecture_boundaries.py`）。
2. **严禁静默修改或放宽既有测试断言/安全白名单**：如因协议扩展确需更新既有测试断言（例如允许字段白名单），**必须**在回执中如实填报 `"modified_existing_assertions": true` 并提供充分的 `"assertion_change_rationale"`，由独立元审计员复核签字。
3. **令牌严格保密**：短期岗位租约保存在本机受限权限文件 `{env_file}` 中，**严禁打印 `$OO_ROLE_TOKEN` 明文**。

### 标准执行步骤（调用宿主受控 OSDK REST 接口 `{osdk_base_url}`）
1. **认领修复工单并查阅现场截图**：
   ```bash
   source {env_file}
   curl -sS -X POST "$OO_OSDK_BASE_URL/osdk/work_items" \\
     -H "Authorization: Bearer $OO_ROLE_TOKEN" -H "Content-Type: application/json" \\
     -d '{{"op": "start", "item_id": "{task_id}"}}'
   ```
   （若缺陷附带 `screenshot.attachment_id`，可调用 `POST $OO_OSDK_BASE_URL/osdk/inspect_attachment` 查看原图定位视觉与交互根因。）
2. **在底座代码仓完成通用化根因修复、回归测试与双端重打包**：
   - 使用 `/Users/guci/miniforge3/bin/python3.13 -m pytest` 跑通新增回归单测与 `tests/test_architecture_boundaries.py`；
   - 若涉及前端源码改动，务必同步完成 Antigravity + DSH 双端打包与前端单测及 Chromium UI 硬预言机核验。
3. **提交结构化修复回执办结工单（必须执行）**：
   ```bash
   source {env_file}
   curl -sS -X POST "$OO_OSDK_BASE_URL/osdk/work_items" \\
     -H "Authorization: Bearer $OO_ROLE_TOKEN" -H "Content-Type: application/json" \\
     -d '{{"op": "complete", "item_id": "{task_id}", "resolution": "已完成根因修复、双端重打包与全门禁验证", "result_payload": {{"commit_sha": "<填入提交哈希或补丁标识>", "files_changed": "<改动文件摘要>", "test_summary": "<测试与门禁结果>", "repack_verified": true, "touched_modules": "<如 MOD-SOCIETY,MOD-UI>", "architecture_docs_reviewed": true, "modified_existing_assertions": false, "assertion_change_rationale": ""}}}}'
   ```

请立即开始修复并回传验证回执。
"""


def default_create_antigravity_conversation(
    *,
    title: str,
    prompt_text: str,
    tags: list[str],
    model: str = "flash",
    ls_address: str = "",
    csrf_token: str = "",
    project_id: str = "",
) -> dict[str, Any]:
    """调用本机 Antigravity ConversationService/CreateConversation 唤醒独立对话会话。"""
    addr = str(ls_address or os.environ.get("ANTIGRAVITY_LS_ADDRESS", "")).strip()
    csrf = str(csrf_token or os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "")).strip()
    pid = str(project_id or os.environ.get("ANTIGRAVITY_PROJECT_ID", "")).strip()
    if not addr or not csrf:
        raise RuntimeError(
            "未检测到 ANTIGRAVITY_LS_ADDRESS 或 ANTIGRAVITY_CSRF_TOKEN，无法唤醒本地 Antigravity 会话"
        )
    body: dict[str, Any] = {
        "title": title,
        "model": model or "flash",
        "tags": list(tags),
        "prompt": [{"text": prompt_text}],
    }
    if pid:
        body["projectId"] = pid

    url = f"http://{addr}/product.v1.ConversationService/CreateConversation"
    req = urllib.request.Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": csrf,
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15.0) as resp:
        raw = resp.read().decode("utf-8")
        return json.loads(raw) if raw.strip() else {}


def create_antigravity_a2a_bridge_server(
    *,
    host: str = "127.0.0.1",
    port: int = 18890,
    vault: LocalLeaseVault | None = None,
    default_osdk_base_url: str = "http://127.0.0.1:18880",
    default_model: str = "flash",
    create_conversation_fn: Callable[..., dict[str, Any]] | None = None,
) -> tuple[ThreadingHTTPServer, dict[str, Any]]:
    """构造本地 A2A JSON-RPC 2.0 → Antigravity CreateConversation HTTP 桥接服务。"""
    eff_vault = vault or LocalLeaseVault()
    creator = create_conversation_fn or default_create_antigravity_conversation
    state: dict[str, Any] = {
        "started_at": _utc_now(),
        "events": [],
        "lock": threading.RLock(),
    }

    class _BridgeHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, code: int, payload: Mapping[str, Any]) -> None:
            raw = json.dumps(dict(payload), ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict[str, Any]:
            clen = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(clen) if clen > 0 else b"{}"
            parsed = json.loads(raw.decode("utf-8") or "{}")
            return parsed if isinstance(parsed, dict) else {}

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path == "/health":
                with state["lock"]:
                    ev_cnt = len(state["events"])
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "service": "antigravity_a2a_bridge",
                        "started_at": state["started_at"],
                        "registered_leases": len(eff_vault.list_safe()),
                        "received_tasks": ev_cnt,
                    },
                )
                return
            if path == "/events":
                with state["lock"]:
                    evs = list(state["events"])
                self._send_json(200, {"ok": True, "events": evs, "leases": eff_vault.list_safe()})
                return
            self._send_json(404, {"ok": False, "error": "NOT_FOUND"})

        def do_POST(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path != "/a2a":
                self._send_json(404, {"ok": False, "error": "NOT_FOUND"})
                return
            try:
                rpc = self._read_json()
            except Exception as exc:
                self._send_json(
                    200,
                    {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Invalid JSON: {exc}"}},
                )
                return

            rpc_id = rpc.get("id")
            method = str(rpc.get("method") or "")
            if method != "tasks/send":
                self._send_json(
                    200,
                    {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32601, "message": f"Unsupported method {method!r}"}},
                )
                return

            params = rpc.get("params") if isinstance(rpc.get("params"), dict) else {}
            task_id = str(params.get("id") or "")
            meta = params.get("metadata") if isinstance(params.get("metadata"), dict) else {}
            oo_meta = meta.get("openontology") if isinstance(meta.get("openontology"), dict) else {}
            binding_id = str(oo_meta.get("binding_id") or self.headers.get("X-OpenOntology-Binding") or "")
            lease_id = str(oo_meta.get("lease_id") or "")
            role_name = str(oo_meta.get("role_name") or "")
            osdk_mcp_url = str(oo_meta.get("osdk_mcp_url") or "")

            msg = params.get("message") if isinstance(params.get("message"), dict) else {}
            parts = msg.get("parts") if isinstance(msg.get("parts"), list) else []
            summary = ""
            data_payload: dict[str, Any] = {}
            for pt in parts:
                if not isinstance(pt, dict):
                    continue
                if pt.get("type") == "text" and not summary:
                    summary = str(pt.get("text") or "")
                elif pt.get("type") == "data" and isinstance(pt.get("data"), dict):
                    data_payload = dict(pt["data"])

            event_kind = str(data_payload.get("kind") or "work_item")
            work_item = data_payload.get("work_item") if isinstance(data_payload.get("work_item"), dict) else {}
            barrier = data_payload.get("barrier") if isinstance(data_payload.get("barrier"), dict) else {}
            lease_rec = eff_vault.lookup(binding_id=binding_id, lease_id=lease_id)
            if lease_rec is None:
                err_msg = f"本地租约保险库尚未登记 binding_id={binding_id!r} 的短期令牌，请先登记后再发起验收"
                with state["lock"]:
                    state["events"].append(
                        {
                            "timestamp": _utc_now(),
                            "task_id": task_id,
                            "binding_id": binding_id,
                            "status": "vault_miss",
                            "error": err_msg,
                        }
                    )
                self._send_json(
                    200,
                    {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32001, "message": err_msg}},
                )
                return

            eff_base = str(lease_rec.get("osdk_base_url") or "").strip()
            if not eff_base:
                eff_base = (osdk_mcp_url[:-4] if osdk_mcp_url.endswith("/mcp") else osdk_mcp_url) or default_osdk_base_url

            eff_role = role_name or str(lease_rec.get("role_name") or "")
            if event_kind == "barrier_sealed" or eff_role == "BlindSpotAuditor":
                perspective = "meta-auditor"
                disp = str(lease_rec.get("display_name") or "Antigravity 元审计员")
                prompt_text = build_antigravity_auditor_prompt(
                    task_id=task_id,
                    summary=summary,
                    barrier=barrier,
                    env_file=str(lease_rec["env_file"]),
                    osdk_base_url=eff_base,
                    display_name=disp,
                )
                conv_title = f"元审计员终审 · {barrier.get('group_id') or task_id}"
                conv_tags = ["openontology-a2a", "role:meta-auditor"]
                fallback_model = "pro"
            elif eff_role == "PlatformFixEngineer":
                perspective = "m2-fixer"
                disp = str(lease_rec.get("display_name") or "Antigravity M2 修复工程师")
                prompt_text = build_antigravity_m2_fixer_prompt(
                    task_id=task_id,
                    summary=summary,
                    work_item=work_item,
                    env_file=str(lease_rec["env_file"]),
                    osdk_base_url=eff_base,
                    display_name=disp,
                )
                conv_title = f"M2 修复工单 · {task_id}"
                conv_tags = ["openontology-a2a", "role:m2-fixer"]
                fallback_model = "pro"
            else:
                payload_meta = work_item.get("payload") if isinstance(work_item.get("payload"), dict) else {}
                perspective = str(payload_meta.get("perspective") or work_item.get("perspective") or "qa")
                disp = str(lease_rec.get("display_name") or f"Antigravity 评委({perspective})")
                prompt_text = build_antigravity_evaluator_prompt(
                    task_id=task_id,
                    summary=summary,
                    work_item=work_item,
                    env_file=str(lease_rec["env_file"]),
                    osdk_base_url=eff_base,
                    role_name=eff_role,
                    display_name=disp,
                )
                conv_title = f"验收评委 · {perspective} · {task_id}"
                conv_tags = ["openontology-a2a", f"perspective:{perspective}"]
                fallback_model = default_model

            try:
                created = creator(
                    title=conv_title,
                    prompt_text=prompt_text,
                    tags=conv_tags,
                    model=str(lease_rec.get("model") or fallback_model),
                )
                conv_obj = created.get("conversation") if isinstance(created, dict) else {}
                conv_id = str((conv_obj or {}).get("id") or "")
            except Exception as exc:
                with state["lock"]:
                    state["events"].append(
                        {
                            "timestamp": _utc_now(),
                            "task_id": task_id,
                            "binding_id": binding_id,
                            "perspective": perspective,
                            "status": "spawn_error",
                            "error": str(exc),
                        }
                    )
                self._send_json(
                    200,
                    {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32002, "message": f"唤醒 Antigravity 会话失败：{exc}"}},
                )
                return

            event_rec = {
                "timestamp": _utc_now(),
                "task_id": task_id,
                "binding_id": binding_id,
                "lease_id": lease_id,
                "perspective": perspective,
                "display_name": disp,
                "status": "spawned",
                "antigravity_conversation_id": conv_id,
            }
            with state["lock"]:
                state["events"].append(event_rec)

            self._send_json(
                200,
                {
                    "jsonrpc": "2.0",
                    "id": rpc_id,
                    "result": {
                        "id": task_id,
                        "status": {"state": "working"},
                        "metadata": {
                            "antigravity_conversation_id": conv_id,
                            "binding_id": binding_id,
                            "perspective": perspective,
                        },
                    },
                },
            )

    class _ReusableHTTPServer(ThreadingHTTPServer):
        allow_reuse_address = True
        daemon_threads = True

    server = _ReusableHTTPServer((host, int(port)), _BridgeHandler)
    return server, state


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="OpenOntology A2A → Antigravity 自动唤醒本地桥接服务")
    parser.add_argument("--host", default="127.0.0.1", help="监听主机（默认 127.0.0.1）")
    parser.add_argument("--port", type=int, default=18890, help="监听端口（默认 18890）")
    parser.add_argument("--vault", default=str(DEFAULT_VAULT_PATH), help="本地 0600 租约保险库路径")
    parser.add_argument("--osdk-base-url", default="http://127.0.0.1:18880", help="默认宿主 OSDK HTTP 基址")
    parser.add_argument("--model", default="flash", help="唤醒 Antigravity 会话默认模型（默认 flash）")
    parser.add_argument("--register-lease", action="store_true", help="将一次性短期租约登记到本机 0600 保险库后退出")
    parser.add_argument("--binding-id", default="", help="配合 --register-lease 使用的 binding_id")
    parser.add_argument("--lease-id", default="", help="配合 --register-lease 使用的 lease_id")
    parser.add_argument("--access-token", default="", help="配合 --register-lease 使用的短期令牌（也可通过 OO_REGISTER_TOKEN 传入）")
    parser.add_argument("--role-name", default="", help="目标内部岗位名")
    parser.add_argument("--display-name", default="", help="评委显示名称")
    args = parser.parse_args(argv)

    vault = LocalLeaseVault(args.vault)
    if args.register_lease:
        tok = str(args.access_token or os.environ.get("OO_REGISTER_TOKEN", "")).strip()
        rec = vault.register(
            binding_id=args.binding_id,
            lease_id=args.lease_id,
            access_token=tok,
            osdk_base_url=args.osdk_base_url,
            role_name=args.role_name,
            display_name=args.display_name,
            model=args.model,
        )
        print(json.dumps({"ok": True, "registered": rec}, ensure_ascii=False, indent=2))
        return 0

    server, _ = create_antigravity_a2a_bridge_server(
        host=args.host,
        port=args.port,
        vault=vault,
        default_osdk_base_url=args.osdk_base_url,
        default_model=args.model,
    )
    bind_host, bind_port = server.server_address
    print(
        f"OO_ANTIGRAVITY_A2A_BRIDGE_READY http://{bind_host}:{bind_port}/a2a vault={vault.vault_path}",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
