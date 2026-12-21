"""Evaluator #2: Modeling Capability Evaluator (M2 Meta-Model + ``openontology_builder`` MCP).

Evaluates whether OpenOntology's pure-PIM modeling layer (M2 DSL, PIM purity/liveness gates,
4-diagram Mermaid generation, OpenAPI/A2A exports, action parameter inference, and scenario
simulation) can cleanly model demanding real-world enterprise domains without workarounds.

Runs 5 real enterprise domain challenges strictly through ``create_builder_mcp_server()``
and produces both deterministic hard-oracle scores and a black-box Evidence Packet for an
independent Enterprise Architect AI Judge (who NEVER reads framework source code).
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

from openontology.mcp.builder_tools import create_builder_mcp_server


MODELING_ACTIVE_EXPLORER_PROMPT = """你是一位**真实的企业领域建模师（正在使用 OpenOntology v4 构建全新业务系统）**。
你不是事后看报告的审卷人，而是**亲自上手用平台建模、探索边界、故意试错并挑刺的真实使用者**。

### 严格黑盒边界
- **严禁**阅读 `openontology/` 或 `examples/` 下的平台源码；
- **允许**查阅面向用户的建模技能手册（`oo-builder` SKILL.md）与 `openontology_builder` 工具说明，并直接调用真实的 `openontology_builder` 工具（`check_pim_gates`、`inspect_ontology`、`simulate_scenario`）。

### 本轮业务理念输入
> {business_concept}

### 你的主动探索任务（在一次性工作目录 `{scratch_dir}` 中完成）
1. **从零建模纯 PIM**：在 `{scratch_dir}/domain/` 下写出纯 PIM 本体，完整覆盖用户理念里的每一项硬需求（如主从复合单据与多行明细输入、跨对象不变量、状态机与职责分离、48 小时虚拟时钟 SLA 定时升级、脱敏与多租户数据范围、外部系统/协作者接口、以及对外公开服务窗口）。
2. **用真实 Builder 工具探索与试错**：
   - 调用 `check_pim_gates` 检验纯净度、状态机活性、脱敏防侧信道、治理完整性；
   - 调用 `inspect_ontology` 审视生成的四段式中文 Mermaid 业务蓝图、OpenAPI 3.1、A2A Agent Card 与动作 JSON Schema；
   - 调用 `simulate_scenario` 实跑正向多步流程、推进 48 小时虚拟时钟触发 SLA 升级、并故意触发不变量/权限/状态机负向拦截（`expect_error_code`）验证原子回滚！
3. **如实记录第一人称真实使用摩擦**：
   - 你在建模、写不变量、声明 48 小时定时 SLA、看四段式中文图、导出契约或做沙盘推演时，**哪一步卡壳了？哪一步 M2 表达力别扭或不得不绕弯？哪一条报错看不懂或门禁漏检？**
   - 按 6 个维度（1–5 分）打分，给出 **PASS / FAIL**，并输出按 **P0 / P1 / P2** 分级的 **M2 与 Builder 通用平台能力缺口清单**（绝不纠结一次性 M1 业务细节，只提炼跨行业 M2 通用缺口）。"""


MODELING_BLACKBOX_JUDGE_PROMPT = """你是一位**资深的中国企业架构师兼业务建模评审总监**，正在独立验收一套名为 OpenOntology 的企业领域建模平台（**你完全不能也不应查看平台底层源码，只能依据下方真实的建模输出证据包做黑盒评审**）。

请从「真实企业能否用它无痛建模复杂核心业务（采购主从单据、状态机门禁、跨部门职责分离、多租户与脱敏、时间 SLA 升级、跨行业本体继承）」的常识视角，严格审视证据包中的：
- 5 个企业压力测试场景的硬探针结果（PASS / FAIL 与具体细节）
- 真实产出的四段式业务蓝图 Mermaid 图（系统边界图、核心概念图、状态流转图、业务流程图）是否能让中国业务负责人一眼看懂
- 真实产出的 PIM 门禁拦截能力（是否漏检、报错是否业务可读）
- 真实产出的沙盘推演与接口导出能力（OpenAPI / A2A / 参数推断）

### 评分与输出要求
请按 6 个建模维度（1-5 分）打分并给出 **PASS / FAIL** 总体判定（存在任何 P0 或 P1 必须判 FAIL）：
1. **复合结构表达力**（主从 1:N 明细行、Value 对象、跨实体不变量）
2. **静态门禁完备性**（PIM 纯净度、FSM 活性、悬空角色/权限/委托、脱敏侧信道）
3. **四段式业务图可读性**（面向中国客户的自然中文、零源码噪声、流程与状态准确）
4. **沙盘脑内推演能力**（正向/逆向回滚、时间 SLA 时钟推进、多岗位 SoD）
5. **契约导出与 AI 表单友好度**（OpenAPI 3.1 / A2A Card / 自动编号与外键参数推断）
6. **本体继承与复用能力**（`extends` 多态合并、跨目录盘点）

最后输出按 **P0 阻断 / P1 重要能力缺口 / P2 体验优化** 分级的「M2 与建模工具链演进需求清单」，每条写明：
- 问题现象（引用证据包事实）
- 企业业务影响（为什么真实客户会卡住）
- 通用架构级改造建议（只谈能力契约，不编造源码行号）"""


_CASE_M1_PO_CODE = '''from __future__ import annotations
from typing import ClassVar
from openontology import Entity, InvariantError, Ontology, Ref, Role, TxContext, Value, action, field, sop

po_onto = Ontology("enterprise_procurement")


class MoneyLine(Value):
    sku: str
    qty: int
    unit_price: float


@po_onto.entity
class Supplier(Entity):
    """供应商主数据：管理合作供应商资质与状态。"""
    supplier_id: str = field(primary_key=True, description="供应商编号")
    name: str = field(description="供应商名称")
    status: str = field(default="active", description="合作状态")


@po_onto.entity
class PurchaseOrder(Entity):
    """采购订单：主从单据头表，审批前总额必须与明细行汇总一致。"""
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "draft": ("submitted", "cancelled"),
        "submitted": ("approved", "rejected"),
        "approved": ("closed",),
        "rejected": ("draft", "cancelled"),
        "cancelled": (),
        "closed": (),
    }
    po_id: str = field(primary_key=True, auto_generate=True, id_prefix="PO", description="采购单号")
    supplier_id: Ref[Supplier] = field(description="供应商")
    total_amount: float = field(default=0.0, description="订单总金额")
    status: str = field(default="draft", description="订单状态")

    @action(roles=("Buyer",), description="提交采购单审批")
    def submit(self, tx: TxContext) -> None:
        lines = tx.query(PurchaseOrderLine, po_id=self.po_id)
        if not lines:
            raise InvariantError("采购单至少需要一条明细行才能提交", code="PO_LINES_EMPTY")
        line_sum = round(sum(l.qty * l.unit_price for l in lines), 2)
        if abs(line_sum - round(self.total_amount, 2)) > 0.01:
            raise InvariantError(f"订单总金额 {self.total_amount} 与明细合计 {line_sum} 不一致", code="PO_TOTAL_MISMATCH")
        self.status = "submitted"

    @action(roles=("ProcurementDirector",), description="审批通过采购单")
    def approve(self) -> None:
        self.status = "approved"

    @action(roles=("ProcurementDirector",), description="驳回采购单")
    def reject(self) -> None:
        self.status = "rejected"


@po_onto.entity
class PurchaseOrderLine(Entity):
    """采购明细行：隶属采购单的物料采购项。"""
    line_id: str = field(primary_key=True, auto_generate=True, id_prefix="POL", description="明细行号")
    po_id: Ref[PurchaseOrder] = field(description="所属采购单")
    sku: str = field(description="物料编码")
    qty: int = field(description="采购数量")
    unit_price: float = field(description="单价")


@po_onto.invariant(description="采购明细数量与单价必须大于零")
def positive_line(tx: TxContext) -> None:
    for line in tx.query(PurchaseOrderLine):
        if line.qty <= 0 or line.unit_price <= 0:
            raise InvariantError("明细数量与单价必须为正数", code="PO_LINE_NON_POSITIVE")


@po_onto.action(roles=("Buyer",), description="登记新供应商")
def register_supplier(tx: TxContext, supplier_id: str, name: str) -> str:
    tx.add(Supplier(supplier_id=supplier_id, name=name))
    return supplier_id


@po_onto.action(roles=("Buyer",), description="创建采购订单（支持一次传入多条明细行）")
def create_purchase_order(tx: TxContext, po_id: str, supplier_id: str, lines: list[MoneyLine]) -> str:
    tx.require(Supplier, supplier_id)
    if not lines:
        raise InvariantError("新建采购单必须至少包含一条明细行", code="PO_LINES_EMPTY")
    total = round(sum(l.qty * l.unit_price for l in lines), 2)
    po = PurchaseOrder(po_id=po_id, supplier_id=supplier_id, total_amount=total, status="draft")
    tx.add(po)
    for idx, ln in enumerate(lines, 1):
        tx.add(PurchaseOrderLine(line_id=f"{po_id}-L{idx}", po_id=po_id, sku=ln.sku, qty=ln.qty, unit_price=ln.unit_price))
    return po_id


@po_onto.action(roles=("Buyer",), description="向草稿采购单追加明细行")
def add_po_line(tx: TxContext, line_id: str, po_id: str, sku: str, qty: int, unit_price: float) -> str:
    po = tx.require(PurchaseOrder, po_id)
    if po.status != "draft":
        raise InvariantError("非草稿采购单禁止修改明细行", code="PO_LOCKED_AFTER_SUBMIT")
    tx.add(PurchaseOrderLine(line_id=line_id, po_id=po_id, sku=sku, qty=qty, unit_price=unit_price))
    po.total_amount = round(po.total_amount + qty * unit_price, 2)
    return line_id


@po_onto.role
class Buyer(Role):
    """采购专员：负责创建采购单、维护明细并提交审批。"""
    allowed_actions = ("register_supplier", "create_purchase_order", "add_po_line", "PurchaseOrder.submit")

    @sop(trigger="收到部门采购申请时")
    def create_and_submit(self) -> str:
        return "先核对供应商资质，录入采购明细并提交采购总监审批。"


@po_onto.role
class ProcurementDirector(Role):
    """采购总监：独立复核并审批采购单。"""
    allowed_actions = ("PurchaseOrder.approve", "PurchaseOrder.reject")
'''

_CASE_M2_DIRTY_IO = '''import sqlite3
from openontology import Entity, Ontology, field

dirty = Ontology("dirty_io")

@dirty.entity
class Item(Entity):
    item_id: str = field(primary_key=True)
'''

_CASE_M2_DEADLOCK_FSM = '''from typing import ClassVar
from openontology import Entity, Ontology, field

bad_fsm = Ontology("bad_fsm")

@bad_fsm.entity
class StuckOrder(Entity):
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "pending": ("reviewing",),
        "reviewing": ("pending", "ghost_state"),
    }
    order_id: str = field(primary_key=True)
    status: str = "pending"
'''

_CASE_M2_BROKEN_GOVERNANCE = '''from typing import ClassVar
from openontology import Entity, Ontology, Role, TxContext, action, field

broken_gov = Ontology("broken_governance")

@broken_gov.entity
class Expense(Entity):
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "draft": ("approved",),
        "approved": (),
    }
    exp_id: str = field(primary_key=True)
    secret_tax_id: str = field(default="", masked=True)
    status: str = "draft"

    @action(roles=("GhostRole",), description="无人可执行的悬空动作")
    def approve(self) -> None:
        self.status = "approved"


@broken_gov.role
class Accountant(Role):
    """财务专员（配置了不存在的动作名与不存在的委托对象）"""
    allowed_actions = ("Expense.nonexistent_action",)
    can_delegate_to = ("NonExistentBot",)
'''

_CASE_M3_CLAIMS_CODE = '''from __future__ import annotations
from typing import ClassVar
from openontology import (
    AgentInterface,
    Entity,
    InvariantError,
    Ontology,
    Ref,
    Role,
    Service,
    ServiceInterface,
    TxContext,
    WorkItem,
    action,
    field,
    op,
    skill,
    sop,
)

claims = Ontology("insurance_claims")


@claims.entity
class Policy(Entity):
    """保单主档：记录承保限额与投保人脱敏证件。"""
    policy_id: str = field(primary_key=True, description="保单号")
    holder_name: str = field(description="投保人姓名")
    id_card: str = field(default="", masked=True, description="身份证号")
    coverage_limit: float = field(default=50000.0, description="保障上限")
    region: str = field(default="EAST", rls_tag=True, description="大区")


@claims.entity
class ClaimCase(Entity):
    """理赔案件：涵盖受理、定损、复核与打款全流程。"""
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "filed": ("assessing", "rejected"),
        "assessing": ("reviewed", "rejected"),
        "reviewed": ("paid",),
        "rejected": (),
        "paid": (),
    }
    claim_id: str = field(primary_key=True, auto_generate=True, id_prefix="CLM", description="理赔单号")
    policy_id: Ref[Policy] = field(description="关联保单")
    claim_amount: float = field(description="索赔金额")
    region: str = field(default="EAST", rls_tag=True, description="大区")
    filed_by: str = field(default="", description="受理人")
    status: str = field(default="filed", description="案件状态")


@claims.service
class ClaimIntakeService(Service):
    """理赔对外受理服务：承接客户报案与赔付额测算。"""
    public = True

    @op(readonly=True, description="测算免赔额后的预计赔付金额")
    def estimate_payout(self, claim_amount: float, deductible: float = 500.0) -> dict:
        return {"estimated_payout": max(0.0, round(claim_amount - deductible, 2))}

    @op(roles=("ClaimsAdjuster",), description="受理客户理赔报案并派发外部定损")
    def file_claim(self, tx: TxContext, claim_id: str, policy_id: str, claim_amount: float) -> str:
        pol = tx.require(Policy, policy_id)
        if claim_amount > pol.coverage_limit:
            raise InvariantError("索赔金额超过保单保障上限", code="EXCEEDS_COVERAGE")
        c = ClaimCase(
            claim_id=claim_id,
            policy_id=policy_id,
            claim_amount=claim_amount,
            region=pol.region,
            filed_by=tx.actor.actor_id,
            status="assessing",
        )
        tx.add(c)
        tx.add(
            WorkItem(
                item_id=f"WI-{claim_id}",
                from_role=tx.actor.role,
                to_target="ExternalLossAssessor",
                operation="assess_damage",
                summary=f"请现场定损理赔单 {claim_id}",
                payload={"claim_id": claim_id, "policy_id": policy_id},
            )
        )
        return claim_id


@claims.service_interface
class PolicyRegistryAPI(ServiceInterface):
    """核心保单系统只读查询接口"""
    trust = "untrusted"

    @op(readonly=True, description="查询实时保单承保状态")
    def check_policy_active(self, policy_id: str) -> dict: ...


@claims.service_interface
class PayoutGatewayAPI(ServiceInterface):
    """财务打款银行网关"""
    trust = "trusted"

    @op(description="发起理赔银行打款")
    def transfer_payout(self, claim_id: str, amount: float) -> dict: ...


@claims.agent_interface
class ExternalLossAssessor(AgentInterface):
    """第三方公估定损专员"""
    trust = "counterparty"

    @skill
    def assess_damage(self, claim_id: str) -> dict:
        """现场查勘并回传定损报告"""
        ...


@claims.action(roles=("FinanceReviewer",), description="财务复核通过理赔单（严格职责分离）")
def approve_claim(tx: TxContext, claim_id: str) -> str:
    c = tx.require(ClaimCase, claim_id)
    if c.filed_by == tx.actor.actor_id:
        raise InvariantError("受理人与财务复核人不能为同一操作员", code="SOD_VIOLATION")
    c.status = "reviewed"
    return claim_id


@claims.role
class ClaimsAdjuster(Role):
    """理赔初审专员：受理报案并协调外包定损。"""
    public = True
    allowed_actions = ("ClaimIntakeService.file_claim",)
    can_delegate_to = ("ExternalLossAssessor",)

    @sop(trigger="收到客户出险报案")
    def handle_intake(self) -> str:
        return "核验保单限额后登记理赔单并自动派发外包定损。"


@claims.role
class FinanceReviewer(Role):
    """财务复核专员：独立复核赔付金额与合规性。"""
    allowed_actions = ("approve_claim",)
'''


def run_modeling_evaluator() -> dict[str, Any]:
    """Execute the 5-case M2 + Builder modeling capability pressure test."""
    srv = create_builder_mcp_server()
    checks: list[dict[str, Any]] = []
    evidence: dict[str, Any] = {}

    def record(name: str, passed: bool, detail: str, severity: str = "P1") -> None:
        checks.append({"name": name, "passed": bool(passed), "severity": severity, "detail": detail})

    with tempfile.TemporaryDirectory(prefix="oo_eval_modeling_") as tmp:
        root = Path(tmp)

        # ---- Case M1: Master-Detail Header-Lines + Value List Action ----
        m1_dir = root / "procurement" / "domain"
        m1_dir.mkdir(parents=True)
        m1_file = m1_dir / "procurement_domain.py"
        m1_file.write_text(_CASE_M1_PO_CODE, encoding="utf-8")

        m1_gate = srv.call_tool("check_pim_gates", {"module_path": str(m1_file)})
        m1_insp = srv.call_tool("inspect_ontology", {"module_path": str(m1_file)})
        m1_sim = srv.call_tool(
            "simulate_scenario",
            {
                "module_path": str(m1_file),
                "steps": [
                    {
                        "actor_id": "u_buyer",
                        "role": "Buyer",
                        "action": "register_supplier",
                        "params": {"supplier_id": "SUP-1", "name": "顺丰工业品"},
                    },
                    {
                        "actor_id": "u_buyer",
                        "role": "Buyer",
                        "action": "create_purchase_order",
                        "params": {
                            "po_id": "PO-001",
                            "supplier_id": "SUP-1",
                            "lines": [
                                {"sku": "CPU-01", "qty": 2, "unit_price": 1500.0},
                                {"sku": "RAM-02", "qty": 4, "unit_price": 300.0},
                            ],
                        },
                    },
                    {
                        "actor_id": "u_buyer",
                        "role": "Buyer",
                        "action": "PurchaseOrder.submit",
                        "params": {"po_id": "PO-001"},
                    },
                    {
                        "actor_id": "u_dir",
                        "role": "ProcurementDirector",
                        "action": "PurchaseOrder.approve",
                        "params": {"po_id": "PO-001"},
                    },
                ],
                "dry_run_last": True,
            },
        )
        m1_sim_data = m1_sim.get("data") or {}
        m1_steps_ok = bool(m1_sim.get("ok")) and all(s.get("ok") for s in m1_sim_data.get("steps", []))
        record(
            "m1_header_lines_pim_gates_and_simulation",
            bool(m1_gate.get("ok")) and bool((m1_gate.get("data") or {}).get("passed")) and m1_steps_ok,
            f"gates={m1_gate.get('data', {}).get('passed')}, sim_ok={m1_steps_ok}, steps={len(m1_sim_data.get('steps', []))}",
            "P0",
        )

        # Check M1 action schema for nested list[Value] parameter (`lines`)
        m1_actions = (m1_insp.get("data") or {}).get("actions") or {}
        create_po_meta = m1_actions.get("create_purchase_order") or {}
        create_po_schema = (
            create_po_meta.get("inputSchema")
            or create_po_meta.get("schema")
            or create_po_meta.get("input_schema")
            or {}
        )
        lines_prop = (create_po_schema.get("properties") or {}).get("lines", {})
        record(
            "m1_nested_value_list_json_schema",
            lines_prop.get("type") == "array" and bool(lines_prop.get("items")),
            f"lines_schema={json.dumps(lines_prop, ensure_ascii=False)[:220]}",
            "P1",
        )
        evidence["case_m1_procurement"] = {
            "gates": m1_gate.get("data"),
            "create_po_input_schema": create_po_schema,
            "simulation_steps": m1_sim_data.get("steps"),
            "mermaid": (m1_insp.get("data") or {}).get("mermaid"),
        }

        # ---- Case M2: Dirty PIM Gate Falsification ----
        m2_io = root / "dirty_io.py"
        m2_io.write_text(_CASE_M2_DIRTY_IO, encoding="utf-8")
        g_io = srv.call_tool("check_pim_gates", {"module_path": str(m2_io)})
        record(
            "m2_gate1_blocks_sqlite3_in_pim",
            bool(g_io.get("ok")) and (g_io.get("data") or {}).get("passed") is False,
            f"violations={(g_io.get('data') or {}).get('violations')}",
            "P0",
        )

        m2_fsm = root / "bad_fsm.py"
        m2_fsm.write_text(_CASE_M2_DEADLOCK_FSM, encoding="utf-8")
        g_fsm = srv.call_tool("check_pim_gates", {"module_path": str(m2_fsm)})
        record(
            "m2_fsm_liveness_blocks_cycle_and_ghost_state",
            bool(g_fsm.get("ok")) and (g_fsm.get("data") or {}).get("passed") is False,
            f"violations={(g_fsm.get('data') or {}).get('violations')}",
            "P0",
        )

        m2_gov = root / "broken_gov.py"
        m2_gov.write_text(_CASE_M2_BROKEN_GOVERNANCE, encoding="utf-8")
        g_gov = srv.call_tool("check_pim_gates", {"module_path": str(m2_gov)})
        gov_violations = (g_gov.get("data") or {}).get("violations") or []
        record(
            "m2_governance_gate_catches_dangling_roles_actions_delegations",
            bool(g_gov.get("ok")) and (g_gov.get("data") or {}).get("passed") is False and len(gov_violations) >= 1,
            f"passed={(g_gov.get('data') or {}).get('passed')}, violations={gov_violations}",
            "P1",
        )
        evidence["case_m2_dirty_gates"] = {
            "dirty_io": g_io.get("data"),
            "deadlock_fsm": g_fsm.get("data"),
            "broken_governance": g_gov.get("data"),
        }

        # ---- Case M3: Cross-Boundary Claims + 4-Diagram Mermaid + OpenAPI/A2A ----
        m3_dir = root / "claims" / "domain"
        m3_dir.mkdir(parents=True)
        m3_file = m3_dir / "claims_domain.py"
        m3_file.write_text(_CASE_M3_CLAIMS_CODE, encoding="utf-8")

        m3_gate = srv.call_tool("check_pim_gates", {"module_path": str(m3_file)})
        m3_insp = srv.call_tool("inspect_ontology", {"module_path": str(m3_file)})
        m3_data = m3_insp.get("data") or {}
        mm = m3_data.get("mermaid") or {}
        has_4_diagrams = all(
            (isinstance(mm.get(k), str) and len(mm.get(k, "").strip()) > 20)
            or (isinstance(mm.get(k), dict) and len(mm.get(k, {})) >= 1)
            for k in ("service_boundary", "domain_model", "state_diagrams", "business_process")
        )
        has_zh_diagrams = all(
            any("\u4e00" <= ch <= "\u9fff" for ch in json.dumps(mm.get(k, ""), ensure_ascii=False))
            for k in ("service_boundary", "domain_model", "state_diagrams", "business_process")
        )
        pub_openapi = m3_data.get("public_openapi") or {}
        openapi_paths: dict[str, Any] = {}
        for svc_doc in pub_openapi.values():
            if isinstance(svc_doc, dict) and isinstance(svc_doc.get("paths"), dict):
                openapi_paths.update(svc_doc["paths"])
        a2a_cards = m3_data.get("public_agent_cards") or {}
        record(
            "m3_four_chinese_mermaid_diagrams",
            has_4_diagrams and has_zh_diagrams,
            f"keys={sorted(mm.keys())}, all_non_empty={has_4_diagrams}, all_zh={has_zh_diagrams}",
            "P1",
        )
        record(
            "m3_openapi_and_a2a_contract_exports",
            len(openapi_paths) >= 1 and len(a2a_cards) >= 1,
            f"openapi_paths={sorted(openapi_paths.keys())}, a2a_cards={sorted(a2a_cards.keys())}",
            "P1",
        )
        evidence["case_m3_claims"] = {
            "gates": m3_gate.get("data"),
            "mermaid": mm,
            "openapi_paths": sorted(openapi_paths.keys()),
            "a2a_agent_cards": a2a_cards,
        }

        # ---- Case M4: Builder Temporal SLA Simulation Capability Probe ----
        builder_tools = {t["name"]: t for t in srv.list_tools()}
        sim_schema = (builder_tools.get("simulate_scenario") or {}).get("inputSchema", {}).get("properties", {})
        has_clock_sim = "advance_clock_seconds" in sim_schema and "initial_clock" in sim_schema
        m4_sim = srv.call_tool(
            "simulate_scenario",
            {
                "module_path": str(m1_file),
                "initial_clock": "2026-12-01T00:00:00Z",
                "advance_clock_seconds": 3600,
                "steps": [
                    {
                        "actor_id": "u_buyer",
                        "role": "Buyer",
                        "action": "register_supplier",
                        "params": {"supplier_id": "SUP-NEG", "name": "负向断言供应商"},
                    },
                    {
                        "actor_id": "u_buyer",
                        "role": "Buyer",
                        "action": "create_purchase_order",
                        "params": {"po_id": "PO-BAD", "supplier_id": "SUP-NEG", "lines": []},
                        "expect_error_code": "PO_LINES_EMPTY",
                    },
                ],
            },
        )
        m4_data = m4_sim.get("data") or {}
        m4_ok = (
            has_clock_sim
            and bool(m4_sim.get("ok"))
            and bool(m4_data.get("all_passed"))
            and "2026-12-01T01:00:00" in str(m4_data.get("clock_now") or "")
            and all("role" in s and "actor_id" in s for s in m4_data.get("steps", []))
        )
        record(
            "m4_builder_simulate_scenario_supports_clock_sla",
            m4_ok,
            f"params={sorted(sim_schema.keys())}, clock_now={m4_data.get('clock_now')}, all_passed={m4_data.get('all_passed')}",
            "P1",
        )
        evidence["case_m4_temporal_sla_probe"] = {
            "simulate_scenario_params": sorted(sim_schema.keys()),
            "simulation_result": m4_data,
        }

        # ---- Case M5: Ontology Inheritance (`extends`) + Workspace Discovery ----
        m5_list = srv.call_tool("list_ontologies", {"root_dir": str(root)})
        m5_retail_gate = srv.call_tool("check_pim_gates", {"module_path": "examples.retail_o2c.domain.retail_o2c_domain"})
        m5_retail_insp = srv.call_tool("inspect_ontology", {"module_path": "examples.retail_o2c.domain.retail_o2c_domain"})
        listed_names = sorted(o.get("name", "") for o in (m5_list.get("data") or {}).get("ontologies", []))
        r_entities = sorted(((m5_retail_insp.get("data") or {}).get("entities") or {}).keys())
        record(
            "m5_workspace_discovery_and_extends_inheritance",
            "enterprise_procurement" in listed_names
            and "insurance_claims" in listed_names
            and bool((m5_retail_gate.get("data") or {}).get("passed"))
            and "SalesOrder" in r_entities
            and "RetailStore" in r_entities,
            f"discovered={listed_names}, retail_gates={(m5_retail_gate.get('data') or {}).get('passed')}, retail_entities={len(r_entities)}",
            "P0",
        )
        evidence["case_m5_discovery_and_inheritance"] = {
            "discovered": listed_names,
            "retail_gates": m5_retail_gate.get("data"),
            "retail_entities": r_entities,
            "retail_mermaid_service_boundary": ((m5_retail_insp.get("data") or {}).get("mermaid") or {}).get("service_boundary"),
        }

    passed_count = sum(1 for c in checks if c["passed"])
    failed_p0 = [c for c in checks if not c["passed"] and c["severity"] == "P0"]
    failed_p1 = [c for c in checks if not c["passed"] and c["severity"] == "P1"]
    return {
        "evaluator": "modeling_evaluator",
        "title": "2 号：建模能力 Evaluator（M2 元模型 + Builder 工具链压测）",
        "passed": len(failed_p0) == 0 and len(failed_p1) == 0,
        "summary": {
            "total": len(checks),
            "passed": passed_count,
            "failed": len(checks) - passed_count,
            "failed_p0": len(failed_p0),
            "failed_p1": len(failed_p1),
        },
        "checks": checks,
        "evidence": evidence,
    }


def main() -> int:
    report = run_modeling_evaluator()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
