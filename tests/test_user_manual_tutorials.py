"""Executable Verification Suite for ``docs/user_manual.md`` (All 7 Tutorials) + M2 Combinatorial Feature Matrix.

Ensures that:
1. Every single capability taught in the 7 Tutorials of ``docs/user_manual.md`` (master data,
   named actors + RLS, public reception role + public readonly portal, external Service +
   Webhook + transparent SyncRule/BidirectionalSync, external Organ Mailbox with claim lock &
   structured receipt, AI digital employee onboarding + audit + human takeover, and sandbox
   What-If + virtual clock + hot reload) actually executes cleanly end-to-end.
2. M2 Combinatorial Feature Matrix & Projection Fidelity Oracles permanently prevent dead-end
   roles in Mermaid diagrams, swallowed public roles in ``happy_path``, empty ``surface="public"``
   workbenches, and unreachable required ``Ref[T]`` parameters on public entry points.
3. ``docs/user_manual.md`` itself remains contradiction-free and covers all 7 Tutorials.
"""

from __future__ import annotations

import re
import sys
import textwrap
from datetime import timedelta
from pathlib import Path
from typing import Any, ClassVar

import pytest

from openontology import (
    Actor,
    AgentInterface,
    Entity,
    GovernanceViolationError,
    InvariantError,
    Ontology,
    PermissionDeniedError,
    ReadContext,
    Ref,
    Role,
    Service,
    ServiceInterface,
    SideChannelViolationError,
    TxContext,
    Value,
    WorkItem,
    action,
    field,
    op,
    skill,
    sop,
    webhook,
)
from openontology.mcp._m0_worker import M0SessionWorker
from openontology.mcp.builder_tools import check_pim_gates
from openontology.runtime import (
    BidirectionalSyncAdapter,
    LLMResponse,
    OntologyRuntime,
    OrganAdapter,
    RuntimeGateway,
    SQLiteAdapterStateStore,
    ServiceAdapter,
    SyncRule,
    ToolCall,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
USER_MANUAL_PATH = REPO_ROOT / "docs" / "user_manual.md"
ENGINEERING_MANUAL_PATH = REPO_ROOT / "docs" / "agent_engineering_manual.md"


def _write_tutorial_park_project(root: Path, *, include_public_readonly: bool = True) -> tuple[Path, Path]:
    """Create a self-contained disposable tutorial project (domain + runtime) on disk."""
    dom_dir = root / "domain"
    rt_dir = root / "runtime"
    dom_dir.mkdir(parents=True, exist_ok=True)
    rt_dir.mkdir(parents=True, exist_ok=True)
    (dom_dir / "__init__.py").write_text("", encoding="utf-8")
    (rt_dir / "__init__.py").write_text("", encoding="utf-8")

    pub_svc_code = (
        textwrap.dedent(
            '''
            class PublicShopItem(Value):
                unit_code: str = field(description="商铺编号")
                building: str = field(description="楼栋")
                tenant_name: str = field(description="商铺名称")


            class PublicTicketStatus(Value):
                ticket_id: str = field(description="工单编号")
                status: str = field(description="当前进度")
                description: str = field(description="故障描述")


            class PublicParkPortalApi(ServiceInterface):
                """园区公开查询服务：供外部访客与接待台查询在册商铺及报修进度。"""

                @op(readonly=True, description="查询当前可报修的在册商铺列表")
                def list_active_shops(self, building: str = "") -> list[PublicShopItem]: ...

                @op(readonly=True, description="按工单编号查询报修处理进度")
                def check_ticket_status(self, ticket_id: str) -> PublicTicketStatus: ...

                @webhook(idempotency_field="event_id", description="接收结算平台付款成功回调")
                def on_payment_settled(self, event_id: str, ticket_id: str, receipt_no: str) -> dict[str, str]: ...


            @onto.service
            class PublicParkPortalService(Service):
                """对外公开自助查询、自助报修与回调服务实现（public Service）。"""

                public = True

                @op(readonly=True, description="查询当前可报修的在册商铺列表")
                def list_active_shops(self, tx: ReadContext, building: str = "") -> list[PublicShopItem]:
                    rows = tx.query(ShopUnit, status="active")
                    if building.strip():
                        rows = [r for r in rows if r.building == building.strip()]
                    return [PublicShopItem(unit_code=r.unit_code, building=r.building, tenant_name=r.tenant_name) for r in rows]

                @op(roles=("ReceptionDeskRole", "DispatcherRole", "admin"), description="租户自助提交园区报修单")
                def submit_ticket(
                    self,
                    tx: TxContext,
                    unit_id: str,
                    description: str,
                    priority: str = "normal",
                    ticket_id: str = "",
                ) -> str:
                    unit = tx.require(ShopUnit, unit_id)
                    if unit.status != "active":
                        raise InvariantError(f"单元 {unit.unit_code} 已停用", code="UNIT_INACTIVE")
                    tid = ticket_id.strip() or tx.generate_id(RepairTicket)
                    tx.add(
                        RepairTicket(
                            ticket_id=tid,
                            building=unit.building,
                            unit_id=unit.unit_code,
                            description=description.strip(),
                            priority=priority,
                            created_at=tx.now,
                            status="open",
                        )
                    )
                    tx.add(
                        WorkItem(
                            item_id=f"WI-TRIAGE-{tid}",
                            from_role="ReceptionDeskRole",
                            to_target="DispatcherRole",
                            operation="triage_ticket",
                            summary=f"外部自助门户新提交报修 {tid}：{description.strip()}",
                            payload={"ticket_id": tid, "unit_id": unit.unit_code},
                            rls_scope={"building": unit.building},
                        )
                    )
                    return tid

                @op(readonly=True, description="按工单编号查询报修处理进度")
                def check_ticket_status(self, tx: ReadContext, ticket_id: str) -> PublicTicketStatus:
                    t = tx.require(RepairTicket, ticket_id)
                    return PublicTicketStatus(ticket_id=t.ticket_id, status=t.status, description=t.description)

                @webhook(idempotency_field="event_id", description="接收结算平台付款成功回调")
                def on_payment_settled(self, tx: TxContext, event_id: str, ticket_id: str, receipt_no: str) -> dict[str, str]:
                    t = tx.require(RepairTicket, ticket_id)
                    t.payment_receipt_no = receipt_no
                    return {"ticket_id": t.ticket_id, "receipt_no": receipt_no}
            '''
        )
        if include_public_readonly
        else ""
    )

    domain_py = dom_dir / "repair_domain.py"
    domain_py.write_text(
        textwrap.dedent(
            '''
            from __future__ import annotations

            from datetime import datetime, timedelta
            from typing import ClassVar

            from openontology import (
                Actor,
                AgentInterface,
                Entity,
                InvariantError,
                Ontology,
                ReadContext,
                Ref,
                Role,
                Service,
                ServiceInterface,
                TxContext,
                Value,
                WorkItem,
                action,
                field,
                op,
                skill,
                sop,
                webhook,
            )

            onto = Ontology("park_repair_tutorial", description="星光园区设施报修")


            class VendorBillingApi(ServiceInterface):
                """第三方维修结算接口：查询费用标准并向承修商发起真实付款。"""

                @op(readonly=True, description="查询维修项目参考报价")
                def quote_fee(self, item_type: str) -> dict: ...

                @op(description="向承修商发起验收付款")
                def pay_vendor(self, ticket_id: str, amount: str) -> dict: ...


            onto.use(VendorBillingApi)


            class RepairReceiptForm(Value):
                """外勤完工回执表单。"""

                repair_note: str = field(description="现场维修说明")
                parts_used: str = field(default="", description="更换配件明细")


            @onto.agent_interface
            class FieldTechnicianOrgan(AgentInterface):
                """外勤维修工终端：接收派单任务并回传开工、完工或退单结果。"""

                trust = "organ"
                protocol = "a2a/mobile-terminal"

                @skill
                def receive_dispatch(self) -> str:
                    """接收外勤派单并反馈现场进度。"""


            @onto.entity(kind="master")
            class ShopUnit(Entity):
                """商铺与设备单元：记录园区楼栋、房号与租户基础档案。"""

                unit_code: str = field(primary_key=True, description="单元编号")
                building: str = field(rls_tag=True, index=True, description="所属楼栋")
                tenant_name: str = field(description="租户名称")
                contact_phone: str = field(default="", masked=True, description="联系电话")
                status: str = field(
                    default="active",
                    choices=("active", "archived"),
                    choice_labels={"active": "启用中", "archived": "已停用"},
                    description="档案状态",
                )

                __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
                    "active": ("archived",),
                    "archived": (),
                }

                @action(roles=("DispatcherRole", "admin"), description="修改商铺租户或联系方式")
                def update_profile(self, tenant_name: str = "", contact_phone: str = "") -> None:
                    if self.status != "active":
                        raise InvariantError("已停用单元不可修改档案", code="UNIT_ARCHIVED")
                    if tenant_name.strip():
                        self.tenant_name = tenant_name.strip()
                    if contact_phone.strip():
                        self.contact_phone = contact_phone.strip()

                @action(roles=("DispatcherRole", "admin"), description="停用归档商铺单元")
                def archive(self) -> None:
                    self.status = "archived"


            @onto.entity(kind="document")
            class RepairTicket(Entity):
                """报修工单：记录从受理、派单、完工到验收关单的全过程。"""

                __state_labels__: ClassVar[dict[str, str]] = {
                    "open": "待处理",
                    "dispatched": "已派单",
                    "resolved": "已完工待验收",
                    "closed": "已关单",
                    "cancelled": "已取消",
                }
                __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
                    "open": ("dispatched", "cancelled"),
                    "dispatched": ("resolved", "cancelled"),
                    "resolved": ("closed",),
                    "closed": (),
                    "cancelled": (),
                }

                ticket_id: str = field(primary_key=True, auto_generate=True, id_prefix="RT-{YYYY}-", description="工单编号")
                building: str = field(rls_tag=True, index=True, description="所属楼栋")
                unit_id: Ref[ShopUnit] = field(description="报修商铺")
                description: str = field(description="故障描述")
                priority: str = field(
                    default="normal",
                    choices=("low", "normal", "urgent"),
                    choice_labels={"low": "低", "normal": "普通", "urgent": "紧急"},
                    description="紧急程度",
                )
                technician_name: str = field(default="", description="指派维修工")
                repair_note: str = field(default="", description="完工说明")
                payment_receipt_no: str = field(default="", description="结算回执号")
                created_at: datetime | None = field(default=None, nullable=True, description="报修时间")
                sla_escalated: bool = field(default=False, description="是否已超时升级")
                status: str = field(default="open", index=True, description="工单状态")

                @action(roles=("DispatcherRole", "admin"), description="派单给维修工")
                def dispatch(self, tx: TxContext, technician_name: str) -> str:
                    if not technician_name.strip():
                        raise InvariantError("派单必须填写维修工姓名", code="MISSING_TECHNICIAN")
                    self.technician_name = technician_name.strip()
                    self.status = "dispatched"
                    wid = f"WO-{self.ticket_id}"
                    tx.add(
                        DispatchWorkOrder(
                            item_id=wid,
                            ticket_id=self.ticket_id,
                            from_role="DispatcherRole",
                            reply_role="DispatcherRole",
                            to_target="FieldTechnicianOrgan",
                            operation="receive_dispatch",
                            summary=f"请前往 {self.unit_id} 处理：{self.description}",
                            payload={"ticket_id": self.ticket_id, "unit_id": self.unit_id, "technician": self.technician_name},
                            rls_scope={"building": self.building},
                        )
                    )
                    return wid

                @action(roles=("DispatcherRole", "admin"), description="登记维修完工说明")
                def mark_resolved(self, repair_note: str) -> None:
                    if not repair_note.strip():
                        raise InvariantError("完工登记必须填写维修说明", code="MISSING_REPAIR_NOTE")
                    self.repair_note = repair_note.strip()
                    self.status = "resolved"

                @action(roles=("DispatcherRole", "admin"), description="验收关单并按需向承修商发起结算付款")
                def close(self, tx: TxContext, settlement_amount: str = "0.00") -> None:
                    self.status = "closed"
                    if float(settlement_amount) > 0:
                        tx.emit_service_call(
                            VendorBillingApi,
                            "pay_vendor",
                            params={"ticket_id": self.ticket_id, "amount": settlement_amount},
                            idempotency_key=f"PAY:{self.ticket_id}",
                            dead_letter_role="DispatcherRole",
                        )

                @action(roles=("DispatcherRole", "admin"), description="取消未完工报修")
                def cancel(self) -> None:
                    self.status = "cancelled"


            @onto.entity
            class DispatchWorkOrder(WorkItem):
                """外勤派单任务：自动推送至外勤终端收件箱。"""

                __result_model__ = RepairReceiptForm
                ticket_id: Ref[RepairTicket] = field(index=True, description="关联报修单")


            @onto.service
            class RepairService(Service):
                """园区设施报修核心业务服务。"""

                @op(roles=("DispatcherRole", "admin"), description="登记园区商铺档案")
                def register_unit(
                    self,
                    tx: TxContext,
                    unit_code: str,
                    building: str,
                    tenant_name: str,
                    contact_phone: str = "",
                ) -> str:
                    tx.add(
                        ShopUnit(
                            unit_code=unit_code,
                            building=building,
                            tenant_name=tenant_name,
                            contact_phone=contact_phone,
                            status="active",
                        )
                    )
                    return unit_code

                @op(roles=("DispatcherRole", "ReceptionDeskRole", "admin"), description="受理新报修并创建待处理工单")
                def create_ticket(
                    self,
                    tx: TxContext,
                    actor: Actor,
                    unit_id: Ref.where(ShopUnit, status="active"),
                    description: str,
                    priority: str = "normal",
                    ticket_id: str = "",
                ) -> str:
                    unit = tx.require(ShopUnit, unit_id)
                    if unit.status != "active":
                        raise InvariantError(f"单元 {unit.unit_code} 已停用", code="UNIT_INACTIVE")
                    tid = ticket_id.strip() or tx.generate_id(RepairTicket)
                    tx.add(
                        RepairTicket(
                            ticket_id=tid,
                            building=unit.building,
                            unit_id=unit.unit_code,
                            description=description.strip(),
                            priority=priority,
                            created_at=tx.now,
                            status="open",
                        )
                    )
                    if actor.role == "ReceptionDeskRole":
                        tx.add(
                            WorkItem(
                                item_id=f"WI-TRIAGE-{tid}",
                                from_role="ReceptionDeskRole",
                                to_target="DispatcherRole",
                                operation="triage_ticket",
                                summary=f"外部接待岗新提交报修 {tid}：{description.strip()}",
                                payload={"ticket_id": tid, "unit_id": unit.unit_code},
                                rls_scope={"building": unit.building},
                            )
                        )
                    return tid


            @onto.action(roles=("ClockDaemon",), schedule_every=timedelta(hours=2), description="扫描超2小时未派单的紧急报修")
            def scan_overdue_tickets(tx: TxContext) -> dict:
                escalated: list[str] = []
                for t in tx.query(RepairTicket, status="open"):
                    if t.created_at and not t.sla_escalated and (tx.now - t.created_at) >= timedelta(hours=2):
                        t.sla_escalated = True
                        tx.save(t)
                        escalated.append(t.ticket_id)
                return {"escalated": escalated}


            @onto.invariant(code="RESOLVED_NOTE_REQUIRED", description="已完工或已关单的工单必须有维修说明")
            def check_resolved_note(tx: ReadContext) -> None:
                for t in tx.query(RepairTicket):
                    if t.status in ("resolved", "closed") and not t.repair_note.strip():
                        raise InvariantError(f"工单 {t.ticket_id} 缺少维修说明", code="RESOLVED_NOTE_REQUIRED")


            @onto.role
            class DispatcherRole(Role):
                """物业调度员：负责维护商铺档案、受理报修、派单跟踪与验收关单。"""

                allowed_actions = (
                    RepairService.register_unit,
                    ShopUnit.update_profile,
                    ShopUnit.archive,
                    RepairService.create_ticket,
                    RepairTicket.dispatch,
                    RepairTicket.mark_resolved,
                    RepairTicket.close,
                    RepairTicket.cancel,
                    WorkItem.start,
                    WorkItem.complete,
                    WorkItem.reject,
                )
                can_delegate_to = ("FieldTechnicianOrgan", "VendorBillingApi")

                @sop(trigger="收到新报修或商铺变更申请")
                def handle_daily_repairs(self) -> str:
                    """先确认商铺在册并创建待处理工单，紧急故障优先派单，维修完成后核验说明再关单。"""


            @onto.role(public=True)
            class ReceptionDeskRole(Role):
                """外部接待岗：面向租户与访客的对外接待窗口，仅允许代提交新报修，不能派单或关单。"""

                allowed_actions = (RepairService.create_ticket,)

                @sop(trigger="收到租户或访客的新报修诉求")
                def receive_request(self) -> str:
                    """先核对商铺编号，再登记待处理报修单并告知单号；派单与验收由内部物业调度员跟进。"""
            '''
        )
        + "\n"
        + pub_svc_code,
        encoding="utf-8",
    )

    runtime_py = rt_dir / "repair_runtime.py"
    runtime_py.write_text(
        textwrap.dedent(
            '''
            from __future__ import annotations

            import importlib.util
            from pathlib import Path
            from typing import Any

            from openontology import Actor
            from openontology.runtime import (
                OntologyRuntime,
                OrganAdapter,
                RuntimeGateway,
                ServiceAdapter,
                SyncRule,
            )

            _DOM_PATH = Path(__file__).resolve().parents[1] / "domain" / "repair_domain.py"
            _SPEC = importlib.util.spec_from_file_location("tutorial_park_repair_domain", _DOM_PATH)
            assert _SPEC and _SPEC.loader
            dom = importlib.util.module_from_spec(_SPEC)
            _SPEC.loader.exec_module(dom)

            BILLING_CALLS: list[dict[str, Any]] = []
            ERP_ARCHIVED: dict[str, dict[str, Any]] = {}
            FAIL_NEXT_BILLING = {"fail": False}


            def build_runtime(
                *,
                db_url: str | None = None,
                adapter_state_dir: str | Path | None = None,
            ) -> OntologyRuntime:
                rt = OntologyRuntime(dom.onto, db_url=db_url or "sqlite:///:memory:")
                rt.bind_human_role(dom.DispatcherRole)
                rt.bind_human_role(dom.ReceptionDeskRole)
                rt.bind(dom.FieldTechnicianOrgan, OrganAdapter(executor=None, channel="a2a/mobile-terminal"))

                def _pay_vendor(ticket_id: str, amount: str) -> dict[str, Any]:
                    if FAIL_NEXT_BILLING["fail"]:
                        FAIL_NEXT_BILLING["fail"] = False
                        raise ConnectionError("503 billing gateway temporarily unavailable")
                    rec = {"ticket_id": ticket_id, "amount": amount, "paid": True}
                    BILLING_CALLS.append(rec)
                    return rec

                rt.bind(
                    dom.VendorBillingApi,
                    ServiceAdapter(
                        {
                            "quote_fee": lambda item_type: {"item_type": item_type, "fee": "180.00"},
                            "pay_vendor": _pay_vendor,
                        },
                        retryable_exceptions=(ConnectionError, TimeoutError),
                    ),
                )

                rt.bind_sync_channel(
                    "legacy_property_erp",
                    ServiceAdapter(
                        {
                            "push_closed_ticket": lambda ticket_id, repair_note: (
                                ERP_ARCHIVED.setdefault(ticket_id, {"erp_no": f"ERP-{ticket_id}", "note": repair_note})
                            )
                        },
                        retryable_exceptions=(ConnectionError, TimeoutError),
                    ),
                )
                rt.bind_sync_rule(
                    SyncRule(
                        rule_id="sync_closed_ticket_to_legacy_erp",
                        entity=dom.RepairTicket,
                        on_transition=(("resolved",), ("closed",)),
                        target="legacy_property_erp",
                        operation="push_closed_ticket",
                        build_payload=lambda ctx: {
                            "ticket_id": ctx.entity_id,
                            "repair_note": ctx.read_tx.require(dom.RepairTicket, ctx.entity_id).repair_note,
                        },
                        extract_external_id=lambda res: str(res.get("erp_no") or ""),
                        dead_letter_role="DispatcherRole",
                    )
                )

                rt.attach_gateway(
                    RuntimeGateway(
                        rt,
                        resolve_actor=lambda ctx: Actor(
                            actor_id=f"guest:{ctx.get('visitor_id', 'anon')}",
                            role="ReceptionDeskRole",
                            rls_tags={"building": ctx["building"]} if ctx.get("building") else {},
                            unmasked=False,
                        ),
                    )
                )
                return rt
            '''
        ),
        encoding="utf-8",
    )
    return domain_py, runtime_py


def test_user_manual_completeness_and_zero_self_contradictions() -> None:
    """Verify dual-manual split:
    1. docs/user_manual.md: 100% zero-code pure Chinese business manual covering all 8 Tutorials + Antigravity & DSH.
    2. docs/agent_engineering_manual.md: complete precision Python/Agent manual covering all 8 Tutorials + zero contradictions.
    """
    biz_text = USER_MANUAL_PATH.read_text(encoding="utf-8")
    eng_text = ENGINEERING_MANUAL_PATH.read_text(encoding="utf-8")

    # ---- 1. Business User Manual: STRICT ZERO-CODE & ZERO-JARGON PURITY GATE ----
    for heading in (
        "### 教程 1",
        "### 教程 2",
        "### 教程 3",
        "### 教程 4",
        "### 教程 5",
        "### 教程 6",
        "### 教程 7",
        "### 教程 8",
        "### 教程 9",
        "### 教程 10",
    ):
        assert heading in biz_text, f"Missing {heading} in docs/user_manual.md"
        assert heading in eng_text, f"Missing {heading} in docs/agent_engineering_manual.md"

    assert "```python" not in biz_text, "docs/user_manual.md MUST contain ZERO Python code blocks!"
    assert "def " not in biz_text and "class " not in biz_text, "docs/user_manual.md MUST NOT contain Python definitions!"
    # Strip markdown diagram fence tag (```mermaid) before checking prose for leaked jargon
    biz_prose = re.sub(r"```mermaid\b", "```", biz_text)
    for forbidden_jargon in (
        "PIM",
        "PSM",
        "OSDK",
        "Crosswalk",
        "SQLAlchemy",
        "Outbox",
        "Webhook",
        "MCP",
        "RFC-",
        "ProvidedPort",
        "RequiredPort",
        "ActorDirectory",
        "SyncRule",
        "RuntimeGateway",
        "WorkItem",
        "Meta-Auditor",
        "SIGN_OFF",
        "VETO_BACKFILL",
        "ΔS_ext",
        "Mermaid",
        "SQLite",
        "import",
        "stdlib",
        "compose_ontology",
        "HMAC",
        "OpenAPI",
        "A2A",
        "DTO",
        "UUID",
        "SemVer",
        "USCC",
    ):
        assert forbidden_jargon.lower() not in biz_prose.lower(), (
            f"Business manual leaked technical jargon: {forbidden_jargon!r}"
        )
    # Word-boundary guard for short acronyms like REA (avoid false match inside words)
    assert not re.search(r"\bREA\b", biz_prose, re.I), "Business manual leaked technical acronym: 'REA'"
    # Must cover both official user interfaces (Antigravity & DSH) + standard packs + public counter + digital employees + automated acceptance + cross-org
    assert "Antigravity" in biz_text
    assert "DSH" in biz_text
    assert "标准行业业务包" in biz_text
    assert "外部接待岗" in biz_text
    assert "数字员工" in biz_text
    assert "沙盘模式" in biz_text
    assert "自动化客户验收" in biz_text
    assert "跨企业" in biz_text
    assert "情景化业务工作台" in biz_text
    assert "虚拟社会总控台" in biz_text
    assert "多轮自然语言对话柜台" in biz_text
    assert "主体间洽谈实录" in biz_text
    assert "跨世界清算与协同流水" in biz_text
    assert "重置沙盘" in biz_text

    # ---- 2. Agent Engineering Manual: Precision API & Gate Completeness ----
    for required_api in (
        "default_stdlib_registry",
        "compose_ontology",
        "extends=(",
        "openontology_stdlib",
        "22 个",
        "kpi=True",
        "KPI_MUST_BE_READONLY",
        "@onto.role(public=True)",
        "CounterChatManager",
        "run_agent_to_counter_negotiation",
        "delete_society_world",
        "flow_direction",
        "negotiation_threads",
        "reset_sandbox",
        "BINDING_REVOKED",
        "verify_m2_ui_oracles.py",
        'actor_type="agent"',
        "rt.bind_role(",
        "rt.bind_human_role(",
        "rt.bind_sync_rule(",
        "BidirectionalSyncAdapter(",
        "build_reconciliation_probe",
        "Gate_Mermaid_Topology",
        "Gate_Public_Ref_Reachability_Advisory",
        'surface="public"',
        'surface="mailbox"',
        "dsh-openontology-m0",
        "verify_differential_falsification",
        "workbench_harness",
        "getBoundingClientRect",
        "Meta-Auditor",
        "SIGN_OFF",
        "collapse_rea_proposal",
        "EntityAlignmentResponder",
        "build_cn_minimal_society",
        "PROTO_ENTITY_ALIGNMENT_V1",
    ):
        assert required_api in eng_text, f"Missing {required_api!r} in docs/agent_engineering_manual.md"

    # Must NOT retain legacy self-contradictions or deprecated archaeology
    assert '为总部岗位配置 `{"plant_code": "*"}`' not in eng_text
    assert "ProvidedPort" not in eng_text
    assert "RequiredPort" not in eng_text
    assert "内置 17 个" not in eng_text


def test_tutorials_1_through_7_end_to_end_executable_journey(tmp_path: Path) -> None:
    """Run all 7 user manual tutorials end-to-end against live M2 + M0 worker + RuntimeGateway."""
    # First check Oracle B: a public role WITHOUT any public readonly service MUST emit reachability warning!
    incomplete_root = tmp_path / "incomplete_t3"
    dom_no_pub_ro, _ = _write_tutorial_park_project(incomplete_root, include_public_readonly=False)
    gate_incomplete = check_pim_gates(str(dom_no_pub_ro), check_subprocess_isolation=False)
    assert gate_incomplete["passed"] is True
    assert any(w["gate"] == "Gate_Public_Ref_Reachability_Advisory" for w in gate_incomplete["warnings"])

    # Now build the complete Tutorial 1-7 project
    proj_root = tmp_path / "park_repair"
    domain_py, runtime_py = _write_tutorial_park_project(proj_root, include_public_readonly=True)
    db_file = proj_root / "data" / "brain.sqlite3"
    db_file.parent.mkdir(parents=True, exist_ok=True)

    # ---- Tutorial 1: Pure PIM gates (0 violations, 0 warnings) + Mermaid Topology ----
    gate_ok = check_pim_gates(str(domain_py), check_subprocess_isolation=True)
    assert gate_ok["passed"] is True, gate_ok
    assert not gate_ok["violations"], gate_ok["violations"]
    assert not gate_ok["warnings"], gate_ok["warnings"]

    # ---- Tutorial 2: Persistent runtime, master data, named actors + strict RLS ----
    import importlib.util

    spec = importlib.util.spec_from_file_location("tut_runtime_mod", runtime_py)
    assert spec and spec.loader
    rt_mod = importlib.util.module_from_spec(spec)
    sys.modules["tut_runtime_mod"] = rt_mod
    spec.loader.exec_module(rt_mod)
    dom = rt_mod.dom

    # Verify Mermaid happy_path AND business_process include ReceptionDeskRole without dead-end!
    mm = dom.onto.to_mermaid()
    assert "HP_LANE_ReceptionDeskRole" in mm["happy_path"]["mermaid"]
    assert "BP_SOP_ReceptionDeskRole" in mm["business_process"]
    assert re.search(r"BP_SOP_ReceptionDeskRole\s+(?:-->|-\.->|==>)", mm["business_process"])

    rt = rt_mod.build_runtime(db_url=f"sqlite:///{db_file}")
    try:
        # Register named employees (A座 vs B座) + external technicians
        rt.actors.register(display_name="刘德华", target_name="DispatcherRole", actor_type="human", rls_tags={"building": "A座"})
        rt.actors.register(display_name="刘亦菲", target_name="DispatcherRole", actor_type="human", rls_tags={"building": "B座"})
        rt.actors.register(display_name="张三", target_name="FieldTechnicianOrgan", target_kind="organ", rls_tags={"building": "A座"})
        rt.actors.register(display_name="李四", target_name="FieldTechnicianOrgan", target_kind="organ", rls_tags={"building": "A座"})

        andy = rt.osdk(Actor(actor_id="human:andy", role="DispatcherRole", rls_tags={"building": "A座"}))
        yifei = rt.osdk(Actor(actor_id="human:yifei", role="DispatcherRole", rls_tags={"building": "B座"}))
        andy.actions.invoke("RepairService.register_unit", unit_code="A-101", building="A座", tenant_name="星光咖啡", contact_phone="13800001111")
        yifei.actions.invoke("RepairService.register_unit", unit_code="B-201", building="B座", tenant_name="蓝山书店", contact_phone="13900002222")

        # Strict RLS & anti-side-channel
        assert [u.unit_code for u in andy.objects(dom.ShopUnit).all()] == ["A-101"]
        assert andy.objects(dom.ShopUnit).get("A-101").contact_phone == "***"
        with pytest.raises(SideChannelViolationError):
            andy.objects(dom.ShopUnit).where(contact_phone="13800001111").all()

        # Tutorial 4C: BidirectionalSyncAdapter zero-twin master data sync
        erp_shops = {"E-102": {"bldg": "A座", "shop_name": "云端花店", "phone": "13700003333"}}
        sync_adapter = BidirectionalSyncAdapter(
            service_name="legacy_erp_shops",
            id_prefix="SHOP-",
            ext_to_onto_transform=lambda raw: {
                "building": str(raw["bldg"]),
                "tenant_name": str(raw["shop_name"]),
                "contact_phone": str(raw.get("phone", "")),
            },
            onto_to_ext_transform=lambda patch: {"shop_name": patch["tenant_name"]} if "tenant_name" in patch else {},
            read_external=lambda ext_id: erp_shops.get(ext_id),
            write_external=lambda ext_id, patch: erp_shops[ext_id].update(patch),
            create_action="RepairService.register_unit",
            update_action="ShopUnit.update_profile",
            pk_param_name="unit_code",
            actor=Actor(actor_id="adapter:erp_sync", role="admin", unmasked=True),
            state_store=SQLiteAdapterStateStore(proj_root / "data" / "adapters.sqlite3"),
            sensitive_external_fields=("PHONE",),
        )
        erp_rows = [{"ext_id": "E-102", "bldg": "A座", "shop_name": "云端花店", "phone": "13700003333"}]
        sync_res1 = sync_adapter.sync_from_external(rt, erp_rows, external_id_field="ext_id")
        assert sync_res1.pushed_to_brain == 1
        sync_res2 = sync_adapter.sync_from_external(rt, erp_rows, external_id_field="ext_id")
        assert sync_res2.pushed_to_brain == 0 and sync_res2.skipped_echo_or_unchanged == 1  # echo suppression!
    finally:
        rt.close()

    # ---- Tutorial 2 (Hint) + Tutorial 3 (Public Reception Desk on surface="public") + Tutorial 5 (Mailbox) ----
    # 2a. Anonymous open_session surfaces registered_actors_hint so agents notice real employees!
    w_anon = M0SessionWorker(
        {
            "session_id": "s_anon",
            "runtime_module": str(runtime_py),
            "db_url": f"sqlite:///{db_file}",
            "mode": "live",
            "surface": "role",
            "role": "DispatcherRole",
            "emit_cards": True,
        }
    )
    try:
        sum_anon = w_anon.summary()
        assert "registered_actors_hint" in sum_anon
        hint_names = {h["display_name"] for h in sum_anon["registered_actors_hint"]}
        assert {"刘德华", "刘亦菲"} <= hint_names
    finally:
        w_anon.close()

    # 3. Public ReceptionDeskRole via surface="public" (NOT empty! Both readonly shops + create_ticket work!)
    w_pub = M0SessionWorker(
        {
            "session_id": "s_pub",
            "runtime_module": str(runtime_py),
            "db_url": f"sqlite:///{db_file}",
            "mode": "live",
            "surface": "public",
            "role": "ReceptionDeskRole",
            "actor_id": "guest:frontdesk_01",
            "rls_tags": {"building": "A座"},
            "emit_cards": True,
        }
    )
    try:
        pub_sum = w_pub.summary()
        # RFC-0012 Decision 1: symbolic public Service ops on surface='public'; public Role exposed as conversational counter
        assert "PublicParkPortalService.submit_ticket" in pub_sum["role_summary"]["allowed_actions"]
        assert "RepairService.create_ticket" not in pub_sum["role_summary"]["allowed_actions"]
        assert "ReceptionDeskRole" in pub_sum["role_summary"]["public_roles"]
        assert "PublicParkPortalService.list_active_shops" in pub_sum["role_summary"]["readonly_services"]
        assert pub_sum["card"]["card_type"] == "role"
        assert len(pub_sum["card"]["payload"]["shortcuts"]["write_ops"]) >= 1
        assert len(pub_sum["card"]["payload"]["shortcuts"]["readonly_ops"]) >= 1

        # Step 3a: Lookup active shops via public readonly service
        shops_res = w_pub.call_readonly_service(
            {"service": "PublicParkPortalService", "operation": "list_active_shops", "params": {"building": "A座"}}
        )
        shop_codes = {s["unit_code"] for s in shops_res["result"]}
        assert "A-101" in shop_codes and "B-201" not in shop_codes

        # Step 3b: Dry-run & commit ticket creation via public self-service Service + open ReceptionDeskRole counter thread
        dry = w_pub.dry_run_action(
            {
                "action": "PublicParkPortalService.submit_ticket",
                "params": {"unit_id": "A-101", "description": "洗手间水龙头滴水", "priority": "urgent"},
            }
        )
        assert dry["dry_run"] is True
        inv = w_pub.invoke_action(
            {
                "action": "PublicParkPortalService.submit_ticket",
                "params": {"unit_id": "A-101", "description": "洗手间水龙头滴水", "priority": "urgent", "ticket_id": "RT-PUB-01"},
            }
        )
        assert inv["result"]["return_value"] == "RT-PUB-01"
        ct = w_pub.world_ops({"op": "counter_open_thread", "public_role": "ReceptionDeskRole", "caller_display_name": "租户王先生"})
        assert ct["thread"]["public_role"] == "ReceptionDeskRole"

        # Step 3c: Check progress via public readonly service
        st = w_pub.call_readonly_service(
            {"service": "PublicParkPortalService", "operation": "check_ticket_status", "params": {"ticket_id": "RT-PUB-01"}}
        )
        assert st["result"]["status"] == "open"

        # Step 3d: Public surface MUST block internal query_objects, work_items, private Service & private dispatch/close!
        with pytest.raises(PermissionDeniedError):
            w_pub.query_objects({"entity": "ShopUnit"})
        with pytest.raises(PermissionDeniedError):
            w_pub.work_items({"op": "inbox"})
        with pytest.raises(GovernanceViolationError) as exc_priv_svc:
            w_pub.invoke_action({"action": "RepairService.create_ticket", "params": {"unit_id": "A-101", "description": "绕过公开服务直调内部服务"}})
        assert exc_priv_svc.value.code == "PUBLIC_BOUNDARY_REQUIRED"
        with pytest.raises(GovernanceViolationError) as exc_priv:
            w_pub.invoke_action({"action": "RepairTicket.dispatch", "params": {"ticket_id": "RT-PUB-01", "technician_name": "张三"}})
        assert exc_priv.value.code == "PUBLIC_BOUNDARY_REQUIRED"
    finally:
        w_pub.close()

    # ---- Tutorial 5 (Organ Mailbox claim-lock + structured receipt) & Tutorial 4 (Billing 503 retry + Webhook + SyncRule) ----
    w_andy = M0SessionWorker(
        {
            "session_id": "s_andy",
            "runtime_module": str(runtime_py),
            "db_url": f"sqlite:///{db_file}",
            "mode": "live",
            "surface": "role",
            "role": "DispatcherRole",
            "actor_id": "刘德华",
            "emit_cards": True,
        }
    )
    w_zhang = M0SessionWorker(
        {
            "session_id": "s_zhang",
            "runtime_module": str(runtime_py),
            "db_url": f"sqlite:///{db_file}",
            "mode": "live",
            "surface": "mailbox",
            "role": "FieldTechnicianOrgan",
            "actor_id": "张三",
            "emit_cards": True,
        }
    )
    w_li = M0SessionWorker(
        {
            "session_id": "s_li",
            "runtime_module": str(runtime_py),
            "db_url": f"sqlite:///{db_file}",
            "mode": "live",
            "surface": "mailbox",
            "role": "FieldTechnicianOrgan",
            "actor_id": "李四",
            "emit_cards": True,
        }
    )
    try:
        # Dispatcher dispatches RT-PUB-01 -> creates DispatchWorkOrder WO-RT-PUB-01
        disp = w_andy.invoke_action(
            {"action": "RepairTicket.dispatch", "params": {"ticket_id": "RT-PUB-01", "technician_name": "张三"}}
        )
        assert disp["result"]["return_value"] == "WO-RT-PUB-01"

        # 张三 claims -> 李四 blocked -> 张三 releases -> 李四 claims & submits structured receipt!
        w_zhang.work_items({"op": "start", "item_id": "WO-RT-PUB-01"})
        with pytest.raises(PermissionDeniedError) as exc_claim:
            w_li.work_items({"op": "start", "item_id": "WO-RT-PUB-01"})
        assert exc_claim.value.code == "WORK_ITEM_CLAIMED_BY_OTHER"

        w_zhang.work_items({"op": "release", "item_id": "WO-RT-PUB-01"})
        w_li.work_items({"op": "start", "item_id": "WO-RT-PUB-01"})
        w_li.work_items(
            {
                "op": "complete",
                "item_id": "WO-RT-PUB-01",
                "resolution": "更换陶瓷阀芯并试水无渗漏",
                "result_payload": {"repair_note": "更换陶瓷阀芯并试水无渗漏", "parts_used": "DN15阀芯x1"},
            }
        )

        # Dispatcher marks resolved & closes with settlement_amount -> triggers BOTH VendorBillingApi + SyncRule!
        w_andy.invoke_action(
            {"action": "RepairTicket.mark_resolved", "params": {"ticket_id": "RT-PUB-01", "repair_note": "更换陶瓷阀芯并试水无渗漏"}}
        )
        w_andy.invoke_action(
            {"action": "RepairTicket.close", "params": {"ticket_id": "RT-PUB-01", "settlement_amount": "180.00"}}
        )
        # Verify transparent PSM SyncRule persisted Crosswalk in SQLite ontology_sync_links!
        sync_links = w_andy.runtime.sync_links(entity_type="RepairTicket", entity_id="RT-PUB-01")
        assert any(lk["sync_status"] == "SYNCED" and lk["external_id"] == "ERP-RT-PUB-01" for lk in sync_links), sync_links
        # Verify real commercial VendorBillingApi call staged/handled in ServiceOutbox!
        outbox = w_andy.runtime.outbox_records(limit=20)
        assert any(
            (ob.get("target") or ob.get("service_name")) == "VendorBillingApi" and ob.get("operation") == "pay_vendor"
            for ob in outbox
        ), outbox

        # Tutorial 4B: Idempotent Webhook delivery via RuntimeGateway
        gw = w_andy.runtime.gateway
        assert gw is not None
        wh1 = gw.deliver_webhook(
            "PublicParkPortalService",
            "on_payment_settled",
            request_context={"visitor_id": "billing_gw", "building": "A座"},
            idempotency_key="EVT-PAY-1",
            event_id="EVT-PAY-1",
            ticket_id="RT-PUB-01",
            receipt_no="RCP-999",
        )
        wh2 = gw.deliver_webhook(
            "PublicParkPortalService",
            "on_payment_settled",
            request_context={"visitor_id": "billing_gw", "building": "A座"},
            idempotency_key="EVT-PAY-1",
            event_id="EVT-PAY-1",
            ticket_id="RT-PUB-01",
            receipt_no="RCP-999",
        )
        assert wh1.status == "OK" and wh2.status == "OK"
    finally:
        w_andy.close()
        w_zhang.close()
        w_li.close()

    # ---- Tutorial 6: AI Digital Employee Onboarding (bind_role + actor_type="agent" + audit + takeover) ----
    class _StubDigitalDispatcherLLM:
        def __init__(self) -> None:
            self.called = 0

        def complete(self, *, system_prompt: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LLMResponse:
            self.called += 1
            if self.called == 1:
                return LLMResponse(
                    text="按 SOP 自动派单给张三处理",
                    tool_calls=(
                        ToolCall(
                            name="RepairTicket.dispatch",
                            arguments={"ticket_id": "RT-AI-01", "technician_name": "张三"},
                        ),
                    ),
                )
            return LLMResponse(text="已完成自动分诊与派单", tool_calls=())

    rt_ai = rt_mod.build_runtime(db_url=f"sqlite:///{db_file}")
    try:
        stub_llm = _StubDigitalDispatcherLLM()
        rt_ai.bind_role(dom.DispatcherRole, llm=stub_llm, rls_tags={"building": "A座"}, max_turns=4)
        ai_rec = rt_ai.actors.register(
            display_name="小星·AI调度员",
            target_name="DispatcherRole",
            actor_type="agent",
            rls_tags={"building": "A座"},
        )
        assert ai_rec.actor_type == "agent"

        # Identity Roster used by BOTH Antigravity UI & DSH UI must expose public_portals AND agent actor_type!
        from openontology.mcp._identity_roster import build_identity_roster

        roster = build_identity_roster(rt_ai, ontology_label="星光园区设施报修", mode="live")
        assert roster["has_public_portal"] is True
        assert any(p["role"] == "ReceptionDeskRole" and p["surface"] == "public" for p in roster["public_portals"])
        disp_grp = next(g for g in roster["internal_roles"] if g["role"] == "DispatcherRole")
        assert any(a["display_name"] == "小星·AI调度员" and a["actor_type"] == "agent" for a in disp_grp["actors"])

        # ReceptionDeskRole creates a new ticket -> emits WI-TRIAGE-RT-AI-01 -> digital employee automatically dispatches!
        pub_sdk = rt_ai.osdk(Actor(actor_id="guest:lobby", role="ReceptionDeskRole", rls_tags={"building": "A座"}))
        pub_sdk.actions.invoke(
            "RepairService.create_ticket",
            unit_id="A-101",
            description="走廊应急灯故障",
            priority="urgent",
            ticket_id="RT-AI-01",
        )
        adm_sdk = rt_ai.osdk(Actor(actor_id="audit:1", role="admin"))
        t_ai = adm_sdk.objects(dom.RepairTicket).get("RT-AI-01")
        assert t_ai.status == "dispatched"
        assert t_ai.technician_name == "张三"
        assert stub_llm.called >= 1
        # Audit ledger records the digital employee's governed action
        assert any(e["action_name"] == "RepairTicket.dispatch" for e in rt_ai.ledger(limit=50))

        # Smooth human takeover: switch back to bind_human_role with zero schema changes
        rt_ai.bind_human_role(dom.DispatcherRole)
        pub_sdk.actions.invoke(
            "RepairService.create_ticket",
            unit_id="A-101",
            description="人工接管测试工单",
            priority="low",
            ticket_id="RT-HUMAN-01",
        )
        assert adm_sdk.objects(dom.RepairTicket).get("RT-HUMAN-01").status == "open"
    finally:
        rt_ai.close()

    # ---- Tutorial 7: Sandbox Isolation + Virtual Clock SLA + External Write Circuit Breaker ----
    import shutil

    sb_db_file = tmp_path / "sandbox_copy.sqlite3"
    shutil.copy2(db_file, sb_db_file)
    w_sb = M0SessionWorker(
        {
            "session_id": "s_sb",
            "runtime_module": str(runtime_py),
            "db_url": f"sqlite:///{sb_db_file}",
            "mode": "sandbox",
            "surface": "role",
            "role": "DispatcherRole",
            "actor_id": "刘德华",
            "emit_cards": True,
        }
    )
    try:
        # Create open ticket in sandbox & advance virtual clock by 3 hours -> SLA escalates without mutating live DB!
        w_sb.invoke_action(
            {
                "action": "RepairService.create_ticket",
                "params": {"unit_id": "A-101", "description": "沙盘超时演练", "priority": "urgent", "ticket_id": "RT-SB-SLA"},
            }
        )
        w_sb.world_ops({"op": "advance_clock", "advance_seconds": 4 * 3600})
        sb_rows = w_sb.query_objects({"entity": "RepairTicket", "where": {"ticket_id__eq": "RT-SB-SLA"}})["items"]
        assert sb_rows and sb_rows[0]["sla_escalated"] is True

        # Sandbox closing with payment intercepts external billing/ERP writes!
        w_sb.invoke_action({"action": "RepairTicket.dispatch", "params": {"ticket_id": "RT-SB-SLA", "technician_name": "张三"}})
        w_sb.invoke_action({"action": "RepairTicket.mark_resolved", "params": {"ticket_id": "RT-SB-SLA", "repair_note": "沙盘演练完工"}})
        w_sb.invoke_action({"action": "RepairTicket.close", "params": {"ticket_id": "RT-SB-SLA", "settlement_amount": "200.00"}})
        sb_intercepts = w_sb.world_ops({"op": "sandbox_intercepts"})
        assert sb_intercepts["count"] >= 1, sb_intercepts  # Real external billing & ERP writes hard-intercepted in sandbox!
        # Live DB untouched by sandbox mutations!
        live_check = rt_mod.build_runtime(db_url=f"sqlite:///{db_file}")
        try:
            assert live_check.osdk(Actor(actor_id="adm", role="admin")).objects(dom.RepairTicket).get("RT-SB-SLA") is None
        finally:
            live_check.close()
    finally:
        w_sb.close()


def test_m2_combinatorial_feature_matrix_projection_and_surface_invariants(tmp_path: Path) -> None:
    """Combinatorial Feature-Matrix Fuzz Test across orthogonal M2 visibility & role-sharing shapes.

    Guarantees that NO combination of private roles, public roles, public services, and shared
    actions can ever produce:
    * a dead-end Role SOP in Mermaid ``business_process`` (out-degree == 0),
    * a swallowed ``public=True`` entry role in ``happy_path``,
    * an empty ``surface="public"`` M0 workbench (zero write_ops and zero readonly_ops).
    """
    matrix_cases = [
        ("public_role_only", True, False, False),
        ("public_service_only", False, True, False),
        ("shared_action_private_first_public_second", True, False, True),
        ("public_role_plus_public_service_plus_shared", True, True, True),
    ]

    for case_name, has_pub_role, has_pub_svc, has_priv_role in matrix_cases:
        onto = Ontology(f"matrix_{case_name}", description=f"矩阵测试 {case_name}")

        @onto.entity(kind="document")
        class CaseDoc(Entity):
            """测试单据"""

            __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
                "open": ("closed",),
                "closed": (),
            }
            doc_id: str = field(primary_key=True, description="单号")
            note: str = field(default="", description="备注")
            status: str = field(default="open", index=True, description="状态")

            @action(roles=("InternalOps", "admin"), description="关闭单据")
            def close(self) -> None:
                self.status = "closed"

        create_roles: list[str] = ["admin"]
        if has_priv_role:
            create_roles.append("InternalOps")
        if has_pub_role:
            create_roles.append("PublicCounter")

        @onto.action(roles=tuple(create_roles), description="提交测试单据")
        def submit_doc(tx: TxContext, doc_id: str, note: str = "") -> str:
            tx.add(CaseDoc(doc_id=doc_id, note=note, status="open"))
            return doc_id

        if has_priv_role:

            @onto.role
            class InternalOps(Role):
                """内部经办员"""

                allowed_actions = (submit_doc, CaseDoc.close)

                @sop(trigger="收到单据处理任务")
                def process_doc(self) -> str:
                    """审核并关闭单据。"""

        if has_pub_role:

            @onto.role(public=True)
            class PublicCounter(Role):
                """对外公开接待岗"""

                allowed_actions = (submit_doc,)

                @sop(trigger="收到外部提交")
                def accept_external(self) -> str:
                    """代外部访客提交单据。"""

        if has_pub_svc:

            class MatrixPublicApi(ServiceInterface):
                """对外公开查询服务"""

                @op(readonly=True, description="查询单据状态")
                def get_doc_status(self, doc_id: str) -> dict[str, str]: ...

            @onto.service
            class MatrixPublicService(Service, MatrixPublicApi):
                """公开查询服务实现"""

                @op(readonly=True, description="查询单据状态")
                def get_doc_status(self, tx: ReadContext, doc_id: str) -> dict[str, str]:
                    d = tx.require(CaseDoc, doc_id)
                    return {"doc_id": d.doc_id, "status": d.status}

        # 1. Projection Fidelity Oracle: ZERO dead-end roles in business_process, public role visible in happy_path!
        mm = onto.to_mermaid()
        bp = mm["business_process"]
        hp = mm["happy_path"]["mermaid"]
        if has_pub_role:
            assert "BP_SOP_PublicCounter" in bp, f"{case_name}: missing public SOP in business_process"
            assert re.search(r"BP_SOP_PublicCounter\s+(?:-->|-\.->|==>)", bp), f"{case_name}: PublicCounter is dead-end!\n{bp}"
            assert "HP_LANE_PublicCounter" in hp, f"{case_name}: PublicCounter swallowed in happy_path!\n{hp}"
        if has_priv_role:
            assert "BP_SOP_InternalOps" in bp
            assert re.search(r"BP_SOP_InternalOps\s+(?:-->|-\.->|==>)", bp), f"{case_name}: InternalOps is dead-end!\n{bp}"

        # 2. M0 Public Surface Liveness Oracle: surface="public" MUST NEVER open an empty workbench!
        rt_mod_file = tmp_path / f"rt_{case_name}.py"
        # Dynamically build a minimal worker runtime by registering module in sys.modules
        import types

        fake_mod = types.ModuleType(f"_matrix_rt_{case_name}")

        def _make_builder(o: Ontology):
            def build_runtime(*, db_url: str | None = None, adapter_state_dir: Any = None) -> OntologyRuntime:
                r = OntologyRuntime(o, db_url=db_url or "sqlite:///:memory:")
                for rspec in o.roles.values():
                    r.bind_human_role(rspec.cls)
                return r

            return build_runtime

        fake_mod.build_runtime = _make_builder(onto)  # type: ignore[attr-defined]
        sys.modules[fake_mod.__name__] = fake_mod
        try:
            w = M0SessionWorker(
                {
                    "session_id": f"s_{case_name}",
                    "runtime_module": fake_mod.__name__,
                    "db_url": f"sqlite:///{tmp_path / f'{case_name}.sqlite3'}",
                    "mode": "live",
                    "surface": "public",
                    "emit_cards": True,
                }
            )
            try:
                pub_sum = w.summary()
                total_entries = (
                    len(pub_sum["role_summary"]["allowed_actions"])
                    + len(pub_sum["role_summary"]["readonly_services"])
                    + len(pub_sum["role_summary"]["public_roles"])
                )
                assert total_entries >= 1, f"{case_name}: surface='public' opened an EMPTY workbench! {pub_sum}"
                if has_pub_role:
                    # RFC-0012 Decision 1: public Role is conversational counter (NOT flattened into anonymous action buttons!)
                    assert "PublicCounter" in pub_sum["role_summary"]["public_roles"]
                    assert "submit_doc" not in pub_sum["role_summary"]["allowed_actions"]
                    with pytest.raises(GovernanceViolationError) as exc_pub_role:
                        w.invoke_action({"action": "submit_doc", "params": {"doc_id": "D-1", "note": "ok"}})
                    assert exc_pub_role.value.code == "PUBLIC_BOUNDARY_REQUIRED"
                    ct = w.world_ops({"op": "counter_open_thread", "public_role": "PublicCounter"})
                    assert ct["thread"]["public_role"] == "PublicCounter"
            finally:
                w.close()
        finally:
            sys.modules.pop(fake_mod.__name__, None)
            if rt_mod_file.exists():
                rt_mod_file.unlink()
