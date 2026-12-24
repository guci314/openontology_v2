"""Real-User Interactive 3-Evaluator Protocol (User-Manual-Only Prior).

Unlike QA-checklist evaluators that pre-seed framework method names or fixed test rubrics,
this module defines three realistic human user personas whose **SOLE prior knowledge**
about OpenOntology v4 is ``docs/user_manual.md``:

1. **M0 Business Customer** (Browser Explorer): uses the M0 3-card web UI to accomplish
   ordinary daily business goals and sends candid complaints / change requests to the
   Builder or FDE whenever confused, slowed down, or blocked.
2. **Builder User**: reads ONLY ``docs/user_manual.md``, receives the M0 Customer's
   feedback, tries to fix the disposable M1 ``domain/`` model using ``openontology_builder``,
   and replies to the M0 Customer and FDE (noting any platform/manual friction).
3. **FDE User**: reads ONLY ``docs/user_manual.md``, receives requests from the M0 Customer
   and Builder, updates the disposable M1 ``runtime/`` using ``openontology_fde``, and
   replies back (noting any runtime/adapter/manual friction).

Finally, the **Meta-Architect** inspects the 3-party interaction transcript against
``qa/evaluators/constitution.md`` and extracts reusable **M2 / Platform / User Manual**
improvements while discarding disposable M1 tweaks.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

USER_MANUAL_PATH = Path("/Users/guci/work/openontology_v2/docs/user_manual.md")
ENGINEERING_MANUAL_PATH = Path("/Users/guci/work/openontology_v2/docs/agent_engineering_manual.md")
CONSTITUTION_PATH = Path("/Users/guci/work/openontology_v2/qa/evaluators/constitution.md")

# Authoritative 7-Tutorial capability coverage matrix anchored directly to docs/user_manual.md
TUTORIAL_COVERAGE_MATRIX: tuple[dict[str, str], ...] = (
    {"id": "T1", "name": "从零搭起业务系统（主数据、单据、红线与岗位）", "focus": "domain_bootstrap_and_mermaid"},
    {"id": "T2", "name": "主数据维护、日常流转与实名员工上岗", "focus": "master_crud_and_actor_directory"},
    {"id": "T3", "name": "开放外部接待岗与公开只读查询窗口", "focus": "public_role_and_public_surface"},
    {"id": "T4", "name": "接入外部系统 Service、Webhook 与老系统透明同步", "focus": "external_service_sync_and_reconciliation"},
    {"id": "T5", "name": "接入外部人工终端（外勤/审批收件箱）", "focus": "organ_mailbox_and_structured_receipt"},
    {"id": "T6", "name": "上岗 AI 数字员工与人机协同接管", "focus": "digital_employee_role_and_audit"},
    {"id": "T7", "name": "上线后增量演进、隔离沙盘推演与热重载", "focus": "incremental_evolution_sandbox_and_reload"},
)


@dataclass
class InteractionMessage:
    round_no: int
    sender: str  # "m0_customer" | "builder_user" | "fde_user"
    recipients: list[str]
    content: str
    artifacts: list[str] = field(default_factory=list)
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


@dataclass
class InteractionTranscript:
    scenario_slug: str
    scenario_brief: str
    scratch_root: str
    messages: list[InteractionMessage] = field(default_factory=list)

    def append(
        self,
        *,
        round_no: int,
        sender: str,
        recipients: list[str],
        content: str,
        artifacts: list[str] | None = None,
    ) -> None:
        self.messages.append(
            InteractionMessage(
                round_no=round_no,
                sender=sender,
                recipients=list(recipients),
                content=content,
                artifacts=list(artifacts or []),
            )
        )

    def save(self, out_dir: Path) -> tuple[Path, Path]:
        out_dir.mkdir(parents=True, exist_ok=True)
        json_path = out_dir / "interaction_transcript.json"
        md_path = out_dir / "interaction_transcript.md"
        json_path.write_text(
            json.dumps(asdict(self), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        lines = [
            f"# 三方真实用户交互记录：{self.scenario_slug}",
            "",
            f"- 业务场景：{self.scenario_brief}",
            f"- 沙盒目录：`{self.scratch_root}`",
            "",
        ]
        for idx, msg in enumerate(self.messages, start=1):
            rec = ", ".join(msg.recipients)
            lines.extend(
                [
                    f"## 第 {idx} 条（Round {msg.round_no}）· `{msg.sender}` → `{rec}`",
                    "",
                    msg.content.strip(),
                    "",
                ]
            )
            if msg.artifacts:
                lines.append("附件：" + "、".join(f"`{a}`" for a in msg.artifacts))
                lines.append("")
        md_path.write_text("\n".join(lines), encoding="utf-8")
        return json_path, md_path


def build_m0_customer_prompt(
    *,
    app_url: str,
    persona_name: str,
    business_goals: list[str],
    user_manual_excerpt: str = "",
) -> str:
    """Zero-QA-checklist prompt for a real M0 business operator using the browser UI."""
    goals_md = "\n".join(f"{i}. {g}" for i, g in enumerate(business_goals, start=1))
    manual_block = (
        f"\n你手边只有这份给业务员看的操作简介：\n{user_manual_excerpt.strip()}\n"
        if user_manual_excerpt.strip()
        else ""
    )
    return f"""你是真实企业里的业务员工：{persona_name}。
你不懂编程，也不知道任何底层框架、元模型或测试清单。你今天只是打开公司的业务系统 `{app_url}` 来干日常活。
{manual_block}
你今天要办完这些真实业务：
{goals_md}

请像真实员工一样自然地点击、查询、填单、提交、切换岗位审批、核对结果。
在干活的过程中，记住你的真实感受：
- 哪里顺手、省事、一眼看懂？
- 哪里让你愣住、找半天找不到、填表烦琐、点错、报错看不懂、或者觉得“这系统怎么这么设计”？
- 如果你觉得系统少了个功能、表单难填、按钮不对劲、数据不同步或权限不合理，**请直接用大白话给你们公司的「业务建模同事（Builder）」或「系统对接工程师（FDE）」写一段真实吐槽和修改请求**！

结束时请用中文输出三段内容：
1. **我今天办成了什么 / 卡在了哪里**（如实写每件业务的实际结果，不要脑补没点过的页面）
2. **给 Builder（管业务规则和单据字段的同事）的反馈与修改请求**（如果没有就写“暂无”）
3. **给 FDE（管权限、外部 ERP 对接和审批通知的同事）的反馈与修改请求**（如果没有就写“暂无”）
"""


def build_builder_user_prompt(
    *,
    scratch_root: str,
    domain_module_path: str,
    m0_feedback: str,
    fde_feedback: str = "",
) -> str:
    """User-manual-only prompt for a real Builder responding to M0 Customer / FDE feedback."""
    fde_block = f"\n### 来自 FDE 同事的协同消息：\n{fde_feedback.strip()}\n" if fde_feedback.strip() else ""
    return f"""你是这家企业的业务建模师（Builder），负责维护 `{domain_module_path}` 里的业务蓝图。

## 重要约束（真实用户视角）
1. **你的唯一参考手册**是 `{ENGINEERING_MANUAL_PATH}`（业务语义对齐 `{USER_MANUAL_PATH}`）——请先用 `read_file` 阅读研发工程手册中与领域建模相关的章节。
2. **严禁阅读 `/Users/guci/work/openontology_v2/openontology/` 下的框架源码**！你要像真实客户/建模师一样，只凭 `docs/agent_engineering_manual.md` 和 `openontology_builder` 工具（或 `pytest`）自己摸索着解决问题。
3. **只修改 `{scratch_root}` 下的 `domain/` 和 `tests/`**，严禁改动 `/Users/guci/work/openontology_v2/` 仓库里的任何文件，也不要改 `runtime/`。

## 你刚刚收到的内部消息
### 来自 M0 业务同事的吐槽与需求：
{m0_feedback.strip()}
{fde_block}

## 你的任务
1. 阅读 `{USER_MANUAL_PATH}`，判断哪些问题应该由你在 `domain/` 里改业务模型解决，哪些需要你回复说明原因或转给 FDE / 归入系统本身限制（你改不了的就老实说改不了！）。
2. 在 `{domain_module_path}` 中做你认为合理的修改，并用 `openontology_builder` 的 `check_pim_gates` / `inspect_ontology` / `run_domain_tests` 验真。
3. 最后用中文回复两段内容：
   - **回复给 M0 业务同事 & FDE 同事**：你改了什么、没法改什么、需要 FDE 配合什么。
   - **作为真实建模用户的私下吐槽（给平台产品团队看）**：在只看 `docs/user_manual.md` 干活的过程中，手册哪里没写清楚？哪些业务需求在当前 DSL/工具里做起来别扭、做不到、或者不得不写丑陋的绕路代码？
"""


def build_fde_user_prompt(
    *,
    scratch_root: str,
    runtime_module_path: str,
    m0_feedback: str,
    builder_reply: str,
) -> str:
    """User-manual-only prompt for a real FDE responding to M0 Customer & Builder."""
    return f"""你是这家企业的前线部署工程师（FDE），负责维护 `{runtime_module_path}` 里的系统接线、权限配置与演示数据。

## 重要约束（真实用户视角）
1. **你的唯一参考手册**是 `{ENGINEERING_MANUAL_PATH}`——请先用 `read_file` 阅读研发工程手册中与系统接线相关的章节。
2. **严禁阅读 `/Users/guci/work/openontology_v2/openontology/` 下的框架源码**！你要像真实用户一样，只凭 `docs/agent_engineering_manual.md` 和 `openontology_fde` 工具（或 `pytest`）自主完成修改。
3. **只修改 `{scratch_root}` 下的 `runtime/`、`data/` 和 `tests/`**，严禁改动 `/Users/guci/work/openontology_v2/` 仓库里的任何文件，也不要擅自篡改 `domain/`。

## 你刚刚收到的内部消息
### 来自 M0 业务同事的反馈：
{m0_feedback.strip()}

### 来自 Builder 同事的回复与变更说明：
{builder_reply.strip()}

## 你的任务
1. 阅读 `{USER_MANUAL_PATH}`，判断是否需要调整 `{runtime_module_path}` 或重建 `{scratch_root}/data/brain.sqlite3`（如种子数据、岗位绑定、ERP 同步、权限标签等）。
2. 运行 `openontology_fde` 工具（`verify_wiring` / `verify_push_flow` 等）或运行 `{scratch_root}/tests/` 确认接线正常。
3. 最后用中文回复两段内容：
   - **回复给 M0 业务同事 & Builder 同事**：你完成了哪些调整，哪些问题受限于平台能力你无法在 `runtime/` 解决。
   - **作为真实 FDE 用户的私下吐槽（给平台产品团队看）**：在只看 `docs/user_manual.md` 干活的过程中，手册哪里含糊？哪些集成/运行态问题无法优雅解决？
"""


def build_meta_architect_audit_prompt(transcript_md: str) -> str:
    """Prompt template for Meta-Architect auditing the 3-party real-user transcript."""
    return f"""请严格对照 `{CONSTITUTION_PATH}` 审阅下方真实三方用户交互记录（M0 业务员 ↔ Builder ↔ FDE）。

核心铁律：
- M1 与 M0 是一次性可丢弃的试验场；**绝不为了凑合单个 M1 示例打补丁**。
- 重点捕捉那些「M0 业务员吐槽 → Builder/FDE 看了 `user_manual.md` 依然改不动、或被迫写丑陋绕路代码、或三卡片交互本身缺失」的**跨行业共性问题**。

请对交互记录中的每一条真实摩擦给出四选一 + 手册分诊裁决：
- `ACCEPT_M2`：提炼为通用 M2 / Builder / PSM Runtime / FDE / M0 三卡片框架升级需求
- `MANUAL_GAP`：平台已有能力但 `docs/user_manual.md` 没讲清或误导了用户
- `DEFER_TO_CHAT`：应留给 `oo-run` 自然语言对话代理处理，不污染三卡片
- `DISCARD_M1`：纯属一次性 M1 业务字段/文案调整，丢弃不入平台
- `REJECT_UNCONSTITUTIONAL`：违背宪法红线

---
{transcript_md}
"""


if __name__ == "__main__":
    print(
        json.dumps(
            {
                "protocol": "real_user_three_party_loop",
                "sole_prior_manual": str(USER_MANUAL_PATH),
                "engineering_manual": str(ENGINEERING_MANUAL_PATH),
                "manual_exists": USER_MANUAL_PATH.exists(),
                "engineering_manual_exists": ENGINEERING_MANUAL_PATH.exists(),
                "constitution": str(CONSTITUTION_PATH),
                "constitution_exists": CONSTITUTION_PATH.exists(),
                "tutorial_coverage_matrix": list(TUTORIAL_COVERAGE_MATRIX),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
