"""Shared Scenario Planner & Vision Constitution Triage Engine.

Responsibilities (aligned with OpenOntology's M2-first architecture):
1. Maintains the Enterprise Capability Coverage Matrix across 8 core cross-industry patterns.
2. Selects uncovered or weakest quadrants to plan disposable end-to-end M1+M0 challenge
   scenarios that cut vertically through ALL 3 Evaluators:
      Modeling Evaluator (M2/Builder) -> FDE Evaluator (PSM/Runtime) -> UI Evaluator (M0 Cards).
3. Abstracts raw M1-level complaints from the 3 black-box Evaluators UP into constitutional
   M2 / Builder / PSM Runtime / M0-Card Framework requirements, while rejecting M1-only noise
   or unconstitutional feature bloat.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

CONSTITUTION_PATH = Path(__file__).with_name("constitution.md")


@dataclass(frozen=True)
class CapabilityQuadrant:
    id: str
    name: str
    description: str
    target_layers: tuple[str, ...]
    stress_patterns: tuple[str, ...]


COVERAGE_MATRIX: tuple[CapabilityQuadrant, ...] = (
    CapabilityQuadrant(
        id="Q1_MASTER_DETAIL",
        name="主从复合单据与聚合不变量",
        description="1:N 头表+明细行（如采购单/销售订单/报销单）、跨实体金额汇总不变量、嵌套列表参数输入与主从穿透",
        target_layers=("M2", "Builder", "M0_UI"),
        stress_patterns=("Ref[Parent] 反向子表", "list[Value] 明细行入参", "跨对象求和不变量", "审批后锁行"),
    ),
    CapabilityQuadrant(
        id="Q2_SOD_AND_FSM_GATES",
        name="多岗位职责分离与状态机活性门禁",
        description="严格 SoD（制单≠审批）、死锁状态机拦截、悬空角色/动作/委派静态体检、WorkItem 权限隔离",
        target_layers=("M2", "Builder", "M0_UI"),
        stress_patterns=("FSM 环路死锁", "幽灵目标状态", "悬空 allowed_actions/can_delegate_to", "跨岗位 WorkItem 权限"),
    ),
    CapabilityQuadrant(
        id="Q3_TEMPORAL_SLA",
        name="时间驱动规则与 SLA 超时升级",
        description="虚拟时钟推进、到期自动逾期/催办升级、纯 PIM 阶段与 Runtime 阶段一致的时间语义推演",
        target_layers=("M2", "Builder", "PSM_Runtime", "FDE"),
        stress_patterns=("Builder 虚拟时钟推进", "Runtime Clock SLA 触发", "超时自动派发 WorkItem"),
    ),
    CapabilityQuadrant(
        id="Q4_LEGACY_SYNC_RESILIENCE",
        name="异构老系统双向同步与脏数据容错",
        description="增量同步、回声抑制、脑内独有字段保护、批量同步混入单条脏数据时的隔离与死信报告",
        target_layers=("PSM_Runtime", "FDE"),
        stress_patterns=("100% 幂等回声抑制", "大脑独有字段不被覆盖", "单行脏数据隔离与死信", "状态持久化"),
    ),
    CapabilityQuadrant(
        id="Q5_OUTBOUND_FAILURE_AND_SANDBOX",
        name="Post-Commit 推单容错与沙盘外围熔断",
        description="事务提交自动外发、回滚零泄漏、下游 503/超时时的优雅降级与可重试记录、沙盘严格熔断外围写操作",
        target_layers=("PSM_Runtime", "FDE", "M0_UI"),
        stress_patterns=("上游 503 异常不丢脑内提交", "失败派发可观测/可重试", "SandboxAdapterGuard 写熔断+只读放行"),
    ),
    CapabilityQuadrant(
        id="Q6_SECURITY_GATEWAY_MASKING",
        name="公网网关零内泄、多租户 RLS 与全链路防侧信道脱敏",
        description="RuntimeGateway 隔离私有服务与内部实体、跨租户 RLS 隔离、查询/搜索/报错/账本全链路脱敏防侧信道",
        target_layers=("M2", "PSM_Runtime", "FDE", "M0_UI"),
        stress_patterns=("公网阻断私有 Service", "search 不匹配 masked 字段", "ledger 默认脱敏 masked 字段"),
    ),
    CapabilityQuadrant(
        id="Q7_LIST_FINDABILITY_AND_UX",
        name="高密度业务找数与零摩擦单据操作体验",
        description="列表搜索/胶囊筛选/排序/分页、外键可读业务名、金额与时间格式化、试算确认栏首屏可见、提交后顺手下一步",
        target_layers=("M2", "M0_UI"),
        stress_patterns=("自动编号与外键下拉零反转", "高级技术参数折叠", "待办一键直达关联单据", "中文错误兜底"),
    ),
    CapabilityQuadrant(
        id="Q8_INHERITANCE_AND_VISUALS",
        name="本体继承组合与面向中国客户的四图蓝图",
        description="Ontology extends 多态子类合并、跨目录盘点、纯中文四段式 Mermaid 图、OpenAPI/A2A 契约导出",
        target_layers=("M2", "Builder"),
        stress_patterns=("子类共享主键折叠", "四图零英文黑话", "OpenAPI 3.1 + A2A Card 自动生成"),
    ),
)


PLANNER_ABSTRACTION_PROMPT = """你是 OpenOntology v4 的 **共享场景规划师与宪法守门人（Scenario Planner & Constitution Guard）**。

请严格遵守以下《产品理念宪法》：
{constitution}

---

### 你的两项核心任务

1. **M1 → M2 抽象与宪法分诊**：
   下方汇总了本轮 **3 个独立黑盒 Evaluator（1 号界面 / 2 号建模 / 3 号 FDE 集成）** 的真实评测结论。
   其中许多吐槽是以具体 M1 业务案例（例如零售订单、物业报修、采购单、理赔单）表述的——**记住：M1 与 M0 都是一次性可丢弃的测试载体，我们只在 M2 / Builder / PSM Runtime / FDE / M0 通用三卡片框架层工作！**
   请对每一条有效问题执行四选一裁决：
   - `ACCEPT_M2`：抽象剥离行业词，变成通用的 M2 / Builder / Runtime / FDE / M0 卡片框架能力需求（标明 P0 / P1 / P2 与归属层）；
   - `DEFER_TO_CHAT`：应留给 `oo-run` 自然语言对话，不塞进卡片；
   - `DISCARD_M1`：仅属一次性 M1 示例细节，直接丢弃；
   - `REJECT_UNCONSTITUTIONAL`：违背宪法边界，驳回并说明原因。

2. **规划下一轮全新跨层压测场景（Next Disposable M1+M0 Scenario）**：
   对照 8 象限能力覆盖矩阵，选出下一轮最薄弱的 2~3 个象限，设计 1 个**全新垂直行业的一次性压测蓝图**（例如医疗门诊排班与医保结算、制造工单与 BOM 领料、跨境冷链物流履约），明确它将如何纵向打穿 **建模 → FDE 集成 → 界面三卡片** 三层。

### 三路 Evaluator 原始汇总输入
{eval_bundle}
"""


def load_constitution() -> str:
    return CONSTITUTION_PATH.read_text(encoding="utf-8")


def build_planner_prompt(eval_bundle: dict[str, Any]) -> str:
    return PLANNER_ABSTRACTION_PROMPT.format(
        constitution=load_constitution(),
        eval_bundle=json.dumps(eval_bundle, ensure_ascii=False, indent=2, default=str),
    )


def coverage_matrix_summary() -> list[dict[str, Any]]:
    return [asdict(q) for q in COVERAGE_MATRIX]
