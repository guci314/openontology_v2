"""Permanent M2 Orthogonal Multi-Scenario Acceptance & Double-Ratchet Regression Suite.

Covers two layers:
1. Anonymous pure-M2 ratchets for all 7 platform defects surfaced by ``oo-team``'s ``facility_repair``
   black-box UAT:
   - Gate7_Action_Role_Advisory recognizes reserved kernel role ``"system"``;
   - Standalone ``@onto.action`` creators appear on entity table ``create_actions`` (``[+ 新增...]``)
     and no-ledger ontologies get dynamic empty-world onboarding copy;
   - Actions dispatching a new ``WorkItem`` (``dispatch`` / ``reassign``) NEVER prefill ``work_item_id``
     with an already-rejected/completed dead WorkItem ID;
   - ``AgentInterface`` ``@skill`` Chinese descriptions translate ``WorkItem.operation`` in diffs and
     dispatched summaries (zero raw English ``receive_dispatch`` leakage);
   - ``WorkItem.REJECTED`` unifies to ``"已退回"``;
   - ``sdk.work_items.completed()`` includes ``CANCELLED`` tasks for Mailbox history;
   - ``invoke_action`` commits on a ``role`` session immediately return refreshed ``role_dashboard_meta``
     so left sidebar entity count badges update live without leaving the sub-page;
   - FSM-advancing row actions sort ahead of generic non-transition edits.
2. Orthogonal multi-scenario real-ontology regression matrix spanning 5 distinct architectural
   archetypes in ``examples/`` (``facility``, ``person_clockin_demo``, ``erp_procurement``, ``erp_sd``,
   ``clinical_rx``, ``erp_s4_unified``) + batch ``check_pim_gates`` verification.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest

from openontology.mcp.builder_tools import check_pim_gates
from openontology.mcp.m0_tools import create_m0_mcp_server

REPO_ROOT = Path(__file__).resolve().parent.parent


def _write_standalone_organ_fixture(tmp_path: Path) -> tuple[Path, Path]:
    domain_file = tmp_path / "organ_domain_fixture.py"
    domain_file.write_text(
        '''from __future__ import annotations
from typing import Optional
from openontology.dsl import (
    AgentInterface,
    Entity,
    Ontology,
    Ref,
    Role,
    TxContext,
    Value,
    WorkItem,
    action,
    field,
    skill,
    sop,
)

onto = Ontology("organ_action_fixture", description="无台账独立动作与外勤终端测试域")


class TaskOutcome(Value):
    note: str = field(description="完工说明")


@onto.entity(kind="master")
class UnitArchive(Entity):
    """单元档案"""

    unit_code: str = field(primary_key=True, description="单元编号")
    title: str = field(description="单元名称")


@onto.entity(kind="document")
class JobTicket(Entity):
    """服务工单"""

    __transitions__ = {
        "open": ("dispatched", "cancelled"),
        "dispatched": ("open", "cancelled"),
        "cancelled": (),
    }
    __state_labels__ = {
        "open": "待处理",
        "dispatched": "已派单",
        "cancelled": "已取消",
    }

    ticket_id: str = field(primary_key=True, description="工单编号")
    unit_code: Ref[UnitArchive] = field(description="关联单元")
    summary: str = field(description="问题描述")
    assignee: str = field(default="", description="当前负责人")
    status: str = field(default="open", description="工单状态")

    @action(roles=("Coordinator",), description="调整工单描述或补充现场说明")
    def edit_summary(self, tx: TxContext, summary: str) -> str:
        if self.status not in ("open", "dispatched"):
            raise ValueError("当前状态不可改单")
        self.summary = summary
        return self.ticket_id

    @action(roles=("Coordinator",), description="派单")
    def dispatch(
        self,
        tx: TxContext,
        assignee: str,
        work_item_id: Optional[str] = None,
    ) -> str:
        if self.status != "open":
            raise ValueError("仅待处理工单可派单")
        self.assignee = assignee
        self.status = "dispatched"
        wi_id = work_item_id or f"WI-{self.ticket_id}-{assignee}"
        tx.add(
            CrewTask(
                item_id=wi_id,
                from_role="Coordinator",
                to_target="FieldCrewOrgan",
                operation="receive_dispatch",
                summary=f"处理 {self.ticket_id}",
                payload={"ticket_id": self.ticket_id},
                ticket_id=self.ticket_id,
                crew_member=assignee,
                status="OPEN",
            )
        )
        return wi_id

    @action(roles=("Coordinator",), description="取消工单")
    def cancel(self, tx: TxContext, reason: str) -> str:
        if self.status not in ("open", "dispatched"):
            raise ValueError("不可取消")
        self.status = "cancelled"
        for wi in tx.query(CrewTask):
            if wi.payload.get("ticket_id") == self.ticket_id and wi.status in ("OPEN", "IN_PROGRESS"):
                wi.status = "CANCELLED"
                wi.resolution = reason
        return self.ticket_id

    @action(roles=("system",), description="系统回执回退待处理")
    def system_revert(self, tx: TxContext) -> str:
        if self.status in ("dispatched", "in_progress"):
            self.status = "open"
            self.assignee = ""
        return self.ticket_id


@onto.entity
class CrewTask(WorkItem):
    """外勤派单任务"""

    __result_model__ = TaskOutcome
    ticket_id: Ref[JobTicket] = field(default="", description="关联工单")
    crew_member: str = field(default="", description="指派外勤")


@onto.agent_interface
class FieldCrewOrgan(AgentInterface):
    """外勤执行终端"""

    trust = "organ"

    @skill
    def receive_dispatch(self, ticket_id: str) -> dict:
        """接收现场派单任务"""
        ...


@onto.action(roles=("Coordinator",), description="登记单元档案")
def register_unit(tx: TxContext, unit_code: str, title: str) -> str:
    u = UnitArchive(unit_code=unit_code, title=title)
    tx.add(u)
    return unit_code


@onto.action(roles=("Coordinator",), description="提交新工单")
def submit_ticket(tx: TxContext, ticket_id: str, unit_code: Ref[UnitArchive], summary: str) -> str:
    tx.add(JobTicket(ticket_id=ticket_id, unit_code=unit_code, summary=summary))
    return ticket_id


@onto.role
class Coordinator(Role):
    """调度主管"""

    allowed_entities = (UnitArchive, JobTicket, CrewTask)
    can_delegate_to = ("FieldCrewOrgan",)
    allowed_actions = (
        "register_unit",
        "submit_ticket",
        "JobTicket.edit_summary",
        "JobTicket.dispatch",
        "JobTicket.cancel",
    )

    @sop(trigger="工单调度规程")
    def coord_rule(self) -> str:
        return "先登记单元档案，再受理派单。"
''',
        encoding="utf-8",
    )
    rt_file = tmp_path / "organ_runtime_fixture.py"
    rt_file.write_text(
        f'''from __future__ import annotations
import importlib.util
from pathlib import Path
from typing import Any
from openontology.runtime import OntologyRuntime, OrganAdapter

_spec = importlib.util.spec_from_file_location("_organ_dom_mod", {str(domain_file)!r})
assert _spec and _spec.loader
_dom = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_dom)
onto = _dom.onto


def build_runtime(*, db_url: str | None = None, db_path: str | Path | None = None, **kwargs: Any) -> OntologyRuntime:
    eff_url = db_url or (f"sqlite:///{{db_path}}" if db_path else "sqlite:///:memory:")
    rt = OntologyRuntime(onto, db_url=eff_url)
    rt.bind("FieldCrewOrgan", OrganAdapter())
    return rt
''',
        encoding="utf-8",
    )
    return domain_file, rt_file


def test_oo_team_7_m2_platform_ratchets(tmp_path: Path) -> None:
    domain_file, mod_file = _write_standalone_organ_fixture(tmp_path)
    db_path = tmp_path / "organ_fix.db"

    # 1. Gate 7 MUST accept reserved kernel role "system" with ZERO Action_Role warnings!
    gate_res = check_pim_gates(str(domain_file))
    assert gate_res["passed"] is True, gate_res
    role_warns = [w for w in gate_res.get("warnings") or [] if w.get("gate") == "Gate7_Action_Role_Advisory"]
    assert role_warns == [], f"system role must not trigger Gate7_Action_Role_Advisory: {role_warns}"

    srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "sessions.json")
    try:
        opened = srv.call_tool(
            "open_session",
            {"runtime_module": str(mod_file), "db_path": str(db_path), "role": "Coordinator", "mode": "live", "emit_cards": True},
        )
        assert opened["ok"] is True, opened
        sid = opened["data"]["session_id"]

        # 2. No-ledger ontology onboarding copy dynamically avoids "业务台账尚未初始化"
        dash0 = opened["data"]["card"]["payload"]["dashboard"]
        assert dash0["onboarding"] is not None
        assert "业务台账" not in dash0["onboarding"]["subtitle"]
        assert "register_unit" in [a["name"] for a in dash0["onboarding"]["actions"]]

        # 3. Standalone @onto.action appears on entity table create_actions ([+ 新增...])
        unit_tbl = srv.call_tool("query_objects", {"session_id": sid, "entity": "UnitArchive", "limit": 20, "view_mode": "table"})
        assert unit_tbl["ok"] is True, unit_tbl
        assert any(a["action"] == "register_unit" for a in unit_tbl["data"]["card"]["payload"].get("create_actions") or [])

        # 4. Committing write action immediately attaches refreshed role_dashboard_meta (live sidebar badge 0 -> 1!)
        dr1 = srv.call_tool("dry_run_action", {"session_id": sid, "action": "register_unit", "params": {"unit_code": "U-1", "title": "东翼大厅"}})
        p1 = dr1["data"]["card"]["payload"]
        com1 = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid,
                "action": "register_unit",
                "params": {"unit_code": "U-1", "title": "东翼大厅"},
                "expected_params_hash": p1["params_hash"],
                "expected_diff_hash": p1["diff_hash"],
            },
        )
        assert com1["ok"] is True, com1
        meta1 = com1["data"].get("role_dashboard_meta")
        assert meta1 is not None, "invoke_action commit must immediately return refreshed role_dashboard_meta"
        master_items = next(g["items"] for g in meta1["dashboard"]["nav_groups"] if g["key"] == "master")
        assert master_items[0]["count"] == 1

        # Create ticket T-1
        dr2 = srv.call_tool(
            "dry_run_action",
            {"session_id": sid, "action": "submit_ticket", "params": {"ticket_id": "T-1", "unit_code": "U-1", "summary": "主照明闪烁"}},
        )
        p2 = dr2["data"]["card"]["payload"]
        com2 = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid,
                "action": "submit_ticket",
                "params": {"ticket_id": "T-1", "unit_code": "U-1", "summary": "主照明闪烁"},
                "expected_params_hash": p2["params_hash"],
                "expected_diff_hash": p2["diff_hash"],
            },
        )
        assert com2["ok"] is True, com2

        # 5. Row action priority: FSM-advancing `JobTicket.dispatch` MUST sort BEFORE non-FSM `JobTicket.edit_summary`!
        hb = srv.call_tool("get_role_handbook", {"session_id": sid})
        q0 = hb["data"]["card"]["payload"]["dashboard"]["active_queues"][0]
        r_acts = [a["action"] for a in q0["row_actions"]["T-1"]]
        assert r_acts.index("JobTicket.dispatch") < r_acts.index("JobTicket.edit_summary")

        # 6. Dispatch preview & commit diffs translate `receive_dispatch` via AgentInterface @skill Chinese description!
        dr_disp = srv.call_tool(
            "dry_run_action",
            {"session_id": sid, "action": "JobTicket.dispatch", "params": {"ticket_id": "T-1", "assignee": "wang", "work_item_id": "WI-T-1"}},
        )
        assert dr_disp["ok"] is True, dr_disp
        diff_entries = dr_disp["data"]["card"]["payload"]["diffs"]
        wi_diff = next(d for d in diff_entries if d["entity_type"] == "CrewTask")
        assert wi_diff.get("choice_labels", {}).get("operation", {}).get("receive_dispatch") == "接收现场派单任务"
        # Pruned on-demand choice_labels ratchet: unrelated entity diffs MUST NOT carry WorkItem operation maps,
        # and choice_labels on any diff only retains values actually referenced in its changes.
        ticket_diff = next(d for d in diff_entries if d["entity_type"] == "JobTicket")
        assert "operation" not in (ticket_diff.get("choice_labels") or {})
        assert set((wi_diff.get("choice_labels") or {}).get("operation", {}).keys()) == {"receive_dispatch"}

        p_disp = dr_disp["data"]["card"]["payload"]
        com_disp = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid,
                "action": "JobTicket.dispatch",
                "params": {"ticket_id": "T-1", "assignee": "wang", "work_item_id": "WI-T-1"},
                "expected_params_hash": p_disp["params_hash"],
                "expected_diff_hash": p_disp["diff_hash"],
            },
        )
        assert com_disp["ok"] is True, com_disp
        assert com_disp["data"]["card"]["payload"]["dispatched"][0].get("operation_label") == "接收现场派单任务"

        # 7. Organ rejects WI-T-1 -> system reverts T-1 to open -> Re-dispatch detail card MUST NOT prefill dead WI-T-1!
        mb = srv.call_tool(
            "open_session",
            {
                "runtime_module": str(mod_file),
                "db_path": str(db_path),
                "surface": "mailbox",
                "role": "FieldCrewOrgan",
                "actor_id": "organ:wang",
                "mode": "live",
                "emit_cards": True,
            },
        )
        assert mb["ok"] is True, mb
        mb_sid = mb["data"]["session_id"]
        rej = srv.call_tool("work_items", {"session_id": mb_sid, "op": "reject", "item_id": "WI-T-1", "reason": "缺备件"})
        assert rej["ok"] is True, rej

        # Revert T-1 via admin/system so Coordinator can re-dispatch
        adm = srv.call_tool(
            "open_session",
            {"runtime_module": str(mod_file), "db_path": str(db_path), "role": "admin", "mode": "live", "emit_cards": True},
        )
        adm_sid = adm["data"]["session_id"]
        dr_rev = srv.call_tool("dry_run_action", {"session_id": adm_sid, "action": "JobTicket.system_revert", "params": {"ticket_id": "T-1"}})
        pr = dr_rev["data"]["card"]["payload"]
        assert srv.call_tool(
            "invoke_action",
            {
                "session_id": adm_sid,
                "action": "JobTicket.system_revert",
                "params": {"ticket_id": "T-1"},
                "expected_params_hash": pr["params_hash"],
                "expected_diff_hash": pr["diff_hash"],
            },
        )["ok"] is True

        t_detail = srv.call_tool("query_objects", {"session_id": sid, "entity": "JobTicket", "where": {"ticket_id": "T-1"}, "limit": 1})
        assert t_detail["ok"] is True, t_detail
        disp_act = next(a for a in t_detail["data"]["card"]["payload"]["available_actions"] if a["action"] == "JobTicket.dispatch")
        assert "work_item_id" not in (disp_act.get("suggested_params") or {}), (
            f"dispatch action must NEVER prefill dead rejected work_item_id: {disp_act.get('suggested_params')}"
        )

        # 8. Re-dispatch WI-T-2, claim it, RELEASE back to pool (claimed_by=""), then cancel T-1 ->
        #    Mailbox history (`completed()`) MUST still include pooled/released CANCELLED WI-T-2!
        #    AND detail card `related_tables` MUST place subclass field `crew_member` BEFORE verbose `summary`!
        #    AND `open_m0_workbench` switching back to a session sitting on a detail card MUST refresh live status!
        dr_d2 = srv.call_tool(
            "dry_run_action",
            {"session_id": sid, "action": "JobTicket.dispatch", "params": {"ticket_id": "T-1", "assignee": "wang", "work_item_id": "WI-T-2"}},
        )
        pd2 = dr_d2["data"]["card"]["payload"]
        assert srv.call_tool(
            "invoke_action",
            {
                "session_id": sid,
                "action": "JobTicket.dispatch",
                "params": {"ticket_id": "T-1", "assignee": "wang", "work_item_id": "WI-T-2"},
                "expected_params_hash": pd2["params_hash"],
                "expected_diff_hash": pd2["diff_hash"],
            },
        )["ok"] is True
        # Leave Coordinator session focused on T-1 detail card (currently status=dispatched)
        det_before = srv.call_tool("query_objects", {"session_id": sid, "entity": "JobTicket", "where": {"ticket_id": "T-1"}, "limit": 1})
        assert det_before["ok"] is True
        rel_cols = [c["name"] for c in det_before["data"]["card"]["payload"]["related_tables"][0]["columns"]]
        assert rel_cols.index("crew_member") < rel_cols.index("summary"), f"Subclass business field must precede summary: {rel_cols}"

        st_res = srv.call_tool("work_items", {"session_id": mb_sid, "op": "start", "item_id": "WI-T-2"})
        assert st_res["ok"] is True, st_res
        rel_res = srv.call_tool("work_items", {"session_id": mb_sid, "op": "release", "item_id": "WI-T-2"})
        assert rel_res["ok"] is True, rel_res

        # Cancel T-1 via admin while Coordinator session still has stale `dispatched` detail card cached
        dr_can = srv.call_tool("dry_run_action", {"session_id": adm_sid, "action": "JobTicket.cancel", "params": {"ticket_id": "T-1", "reason": "业主撤销"}})
        pc = dr_can["data"]["card"]["payload"]
        assert srv.call_tool(
            "invoke_action",
            {
                "session_id": adm_sid,
                "action": "JobTicket.cancel",
                "params": {"ticket_id": "T-1", "reason": "业主撤销"},
                "expected_params_hash": pc["params_hash"],
                "expected_diff_hash": pc["diff_hash"],
            },
        )["ok"] is True

        # Switch back to Coordinator session via open_m0_workbench -> MUST refresh stale detail card to status=cancelled!
        wb_back = srv.call_tool("open_m0_workbench", {"session_id": sid})
        assert wb_back["ok"] is True, wb_back
        assert wb_back["data"]["card"]["payload"]["fsm"]["current"] == "cancelled", "open_m0_workbench must refresh cached entity detail card"

        mb_inbox = srv.call_tool("work_items", {"session_id": mb_sid, "op": "inbox"})
        assert mb_inbox["ok"] is True, mb_inbox
        hist_obj = mb_inbox["data"]["card"]["payload"]["history"]
        hist_list = hist_obj["items"] if isinstance(hist_obj, dict) else hist_obj
        hist_ids = {h["item_id"]: h["status"] for h in hist_list}
        assert hist_ids.get("WI-T-2") == "CANCELLED", f"Mailbox history must include released/pooled CANCELLED task: {hist_ids}"
    finally:
        srv.session_manager.close_all()


@pytest.mark.parametrize(
    "domain_rel",
    [
        "examples/facility/domain/facility_domain.py",
        "examples/person_clockin_demo/domain/mini_cafe_domain.py",
        "examples/erp_procurement/domain/procurement_domain.py",
        "examples/erp_sd/domain/erp_sd_domain.py",
        "examples/erp_s4_unified/domain/erp_s4_unified_domain.py",
    ],
)
def test_batch_pim_gates_across_orthogonal_example_ontologies(domain_rel: str) -> None:
    path = REPO_ROOT / domain_rel
    assert path.exists(), f"Missing expected benchmark ontology: {domain_rel}"
    res = check_pim_gates(str(path))
    assert res["passed"] is True, f"{domain_rel} failed PIM gates: {res}"
    sys_warns = [
        w for w in res.get("warnings") or []
        if w.get("gate") == "Gate7_Action_Role_Advisory" and "system" in str(w.get("detail") or "")
    ]
    assert sys_warns == [], f"Kernel role 'system' false positive in {domain_rel}: {sys_warns}"


@pytest.mark.parametrize(
    "scenario_id,runtime_rel,role_name,check_entity,expect_onboarding_no_ledger",
    [
        ("facility_organ_standalone", "examples/facility/runtime/facility_runtime.py", "DispatcherRole", "AssetUnit", True),
        ("mini_cafe_service_ledger", "examples/person_clockin_demo/runtime/clockin_demo_runtime.py", "StoreManagerRole", "DrinkMenuItem", False),
        ("erp_procurement_multiline", "examples/erp_procurement/runtime/jsherp_runtime.py", "BuyerRole", "PurchaseOrder", False),
        ("erp_sd_multitenant_masked", "examples/erp_sd/runtime/erp_sd_runtime.py", "SdStewardRole", "SdSalesOrder", False),
        ("clinical_rx_compliance", "examples/_archive/clinical_rx/runtime/clinical_rx_runtime.py", "PharmacistRole", "Prescription", False),
        ("erp_s4_unified_multimodule", "examples/erp_s4_unified/runtime/erp_s4_unified_runtime.py", "S4IntegrationControllerRole", "S4OrderToMakeCase", False),
    ],
)
def test_orthogonal_real_scenarios_situation_workbench_health(
    tmp_path: Path,
    scenario_id: str,
    runtime_rel: str,
    role_name: str,
    check_entity: str,
    expect_onboarding_no_ledger: bool,
) -> None:
    rt_path = REPO_ROOT / runtime_rel
    assert rt_path.exists(), f"Missing expected benchmark runtime: {runtime_rel}"
    db_file = tmp_path / f"{scenario_id}.sqlite3"
    srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / f"{scenario_id}_sessions.json")
    try:
        opened = srv.call_tool(
            "open_session",
            {
                "runtime_module": str(rt_path),
                "db_path": str(db_file),
                "role": role_name,
                "mode": "live",
                "emit_cards": True,
            },
        )
        assert opened["ok"] is True, f"{scenario_id} open_session failed: {opened}"
        sid = opened["data"]["session_id"]
        card = opened["data"]["card"]
        dash = card["payload"].get("dashboard")
        assert isinstance(dash, dict), f"{scenario_id} missing dashboard payload"
        assert len(dash["nav_groups"]) >= 1
        if expect_onboarding_no_ledger and dash.get("onboarding"):
            assert "业务台账" not in dash["onboarding"]["subtitle"]

        # Verify Entity table renders cleanly with row_actions/create_actions metadata and zero exceptions
        tbl = srv.call_tool("query_objects", {"session_id": sid, "entity": check_entity, "limit": 10, "view_mode": "table"})
        assert tbl["ok"] is True, f"{scenario_id} query_objects({check_entity}) failed: {tbl}"
        if scenario_id == "facility_organ_standalone":
            creates = [a["action"] for a in tbl["data"]["card"]["payload"].get("create_actions") or []]
            assert any("register_asset" in c or "asset" in c.lower() for c in creates), f"facility AssetUnit missing create button: {creates}"

        # Verify sandbox isolation preserves live SQLite SHA-256 fingerprint cleanly
        if db_file.exists():
            h_before = hashlib.sha256(db_file.read_bytes()).hexdigest()
            sb = srv.call_tool(
                "open_session",
                {
                    "runtime_module": str(rt_path),
                    "db_path": str(db_file),
                    "role": role_name,
                    "mode": "sandbox",
                    "emit_cards": True,
                },
            )
            assert sb["ok"] is True, f"{scenario_id} sandbox open failed: {sb}"
            h_after = hashlib.sha256(db_file.read_bytes()).hexdigest()
            assert h_before == h_after, f"{scenario_id} sandbox mutated live DB!"
    finally:
        srv.session_manager.close_all()


def test_scenario3_m2_primary_ref_follow_label_and_reply_badge_ratchets(tmp_path: Path) -> None:
    """Pure-M2 anonymous ratchets for Scenario 3 P1-1..P1-4:
    1) Multi-Ref Service edit action MUST NOT leak onto secondary master Entity detail cards;
    2) format_object_label skips free-text remark & follow-ref interaction includes limit=1 and navigates cleanly;
    3) Unread replies increment dashboard inbox_count and light up has_inbox_nav;
    4) Active queue column selector surfaces populated approval_comment + money column automatically;
    5) Sandbox dry_run_preview with staged_outbox clarifies non-external-write in subtitle.
    """
    dom_file = tmp_path / "doc_edit_domain.py"
    dom_file.write_text(
        '''from __future__ import annotations
from decimal import Decimal
from openontology.dsl import (
    AgentInterface,
    Entity,
    Ontology,
    Ref,
    Role,
    Service,
    ServiceInterface,
    TxContext,
    WorkItem,
    field,
    op,
    skill,
)

onto = Ontology("anon_doc_collab", description="匿名多行单据协同域")


@onto.entity(kind="master")
class PartnerMaster(Entity):
    """合作方档案"""
    partner_id: str = field(primary_key=True, description="合作方编号")
    partner_name: str = field(description="合作方名称")


@onto.entity(kind="master")
class HubMaster(Entity):
    """站点档案"""
    hub_id: str = field(primary_key=True, description="站点编号")
    hub_name: str = field(description="站点名称")


@onto.entity(kind="document")
class OrderDoc(Entity):
    """业务单据主表"""
    __transitions__ = {"draft": ("pending", "pushed"), "pending": ("draft", "pushed"), "pushed": ()}
    __state_labels__ = {"draft": "草稿", "pending": "审批中", "pushed": "已外发"}
    doc_id: str = field(primary_key=True, description="单据编号")
    partner_id: Ref[PartnerMaster] = field(description="合作方")
    hub_id: Ref[HubMaster] = field(description="站点")
    total_amount: Decimal = field(default=Decimal("0.00"), description="总金额")
    remark: str = field(default="", description="业务备注")
    approval_comment: str = field(default="", description="审批意见")
    status: str = field(default="draft", description="单据状态")


@onto.entity(kind="document")
class OrderDocLine(Entity):
    """单据明细行"""
    line_id: str = field(primary_key=True, description="明细编号")
    doc_id: Ref[OrderDoc] = field(description="单据编号")
    note: str = field(default="", description="行备注")


@onto.entity
class ReviewTicket(WorkItem):
    """审批待办"""
    doc_id: str = field(description="单据编号")


@onto.service_interface
class ExtLedgerSvc(ServiceInterface):
    """外部台账接口"""
    @op(description="创建外部单据")
    def push_doc(self, doc_id: str, idempotency_key: str) -> dict: ...


@onto.agent_interface
class ReviewerOrgan(AgentInterface):
    """复核终端"""
    trust = "organ"
    @skill
    def review_doc(self, doc_id: str) -> dict:
        """复核单据"""
        ...


@onto.service
class DocOpsService(Service):
    """单据协同服务"""

    @op(roles=("OperatorRole",), description="修改单据并重回草稿")
    def revise_doc(
        self,
        tx: TxContext,
        doc_id: Ref[OrderDoc],
        partner_id: Ref[PartnerMaster],
        hub_id: Ref[HubMaster],
        remark: str = "",
    ) -> dict:
        doc = tx.require(OrderDoc, doc_id)
        doc.partner_id = partner_id
        doc.hub_id = hub_id
        doc.remark = remark
        doc.status = "draft"
        return {"doc_id": doc_id}

    @op(roles=("OperatorRole",), description="外发至外部台账")
    def push_to_ext(self, tx: TxContext, doc_id: Ref[OrderDoc]) -> dict:
        doc = tx.require(OrderDoc, doc_id)
        tx.emit_service_call(
            ExtLedgerSvc,
            "push_doc",
            params={"doc_id": doc_id, "idempotency_key": f"push:{doc_id}"},
            idempotency_key=f"push:{doc_id}",
        )
        doc.status = "pushed"
        return {"doc_id": doc_id}


@onto.action(roles=("admin",), description="初始化夹具")
def seed_fixture(tx: TxContext) -> str:
    tx.add(PartnerMaster(partner_id="PT-1", partner_name="华东伙伴"))
    tx.add(HubMaster(hub_id="HB-1", hub_name="一号主站"))
    tx.add(
        OrderDoc(
            doc_id="DOC-1",
            partner_id="PT-1",
            hub_id="HB-1",
            total_amount=Decimal("15000.00"),
            remark="很长一段常规业务备注（含未闭合括号测试）",
            approval_comment="请核减数量后重提",
            status="draft",
        )
    )
    tx.add(OrderDocLine(line_id="LN-1", doc_id="DOC-1", note="第一行"))
    tx.add(
        ReviewTicket(
            item_id="WI-REV-1",
            doc_id="DOC-1",
            from_role="OperatorRole",
            reply_role="OperatorRole",
            to_target="ReviewerOrgan",
            operation="review_doc",
            summary="复核 DOC-1",
            status="COMPLETED",
            resolution="同意核减后放行",
        )
    )
    return "ok"


@onto.role
class OperatorRole(Role):
    """单据操作员"""
    entities = (PartnerMaster, HubMaster, OrderDoc, OrderDocLine, ReviewTicket)
    allowed_actions = ("DocOpsService.revise_doc", "DocOpsService.push_to_ext")
    can_delegate_to = (ReviewerOrgan,)
''',
        encoding="utf-8",
    )
    rt_file = tmp_path / "doc_edit_runtime.py"
    rt_file.write_text(
        f'''from __future__ import annotations
import importlib.util
from decimal import Decimal
from pathlib import Path
from typing import Any
from openontology.runtime import OntologyRuntime, OrganAdapter, ServiceAdapter

_spec = importlib.util.spec_from_file_location("_anon_doc_dom", {str(dom_file)!r})
assert _spec and _spec.loader
_dom = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_dom)
onto = _dom.onto


class DummyExtImpl:
    def push_doc(self, doc_id: str, idempotency_key: str) -> dict:
        return {{"ok": True, "ext_no": "EXT-999"}}


def build_runtime(*, db_url: str | None = None, db_path: str | Path | None = None, **kwargs: Any) -> OntologyRuntime:
    eff_url = db_url or (f"sqlite:///{{db_path}}" if db_path else "sqlite:///:memory:")
    rt = OntologyRuntime(onto, db_url=eff_url)
    rt.bind("ExtLedgerSvc", ServiceAdapter(DummyExtImpl()))
    rt.bind("ReviewerOrgan", OrganAdapter())
    return rt
''',
        encoding="utf-8",
    )
    db_path = tmp_path / "doc_collab.sqlite3"
    # Seed initial records + 1 completed reply WorkItem
    import importlib.util
    from openontology.runtime.security import Actor

    spec = importlib.util.spec_from_file_location("_rt_seed", str(rt_file))
    assert spec and spec.loader
    rt_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rt_mod)
    rt = rt_mod.build_runtime(db_path=db_path)
    try:
        rt.osdk(Actor(actor_id="system:seed", role="admin")).actions.invoke("seed_fixture")
    finally:
        rt.close()

    srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "doc_sessions.json")
    try:
        opened = srv.call_tool(
            "open_session",
            {"runtime_module": str(rt_file), "db_path": str(db_path), "role": "OperatorRole", "mode": "live", "emit_cards": True},
        )
        assert opened["ok"] is True, opened
        sid = opened["data"]["session_id"]
        dash = opened["data"]["card"]["payload"]["dashboard"]

        # P1-4: Unread replies increment inbox_count and light up has_inbox_nav
        assert dash["has_inbox_nav"] is True
        assert dash["reply_count"] >= 1
        assert dash["inbox_count"] >= 1

        # P1-4: Active queue columns automatically include total_amount & populated approval_comment!
        q0 = dash["active_queues"][0]
        q_col_names = [c["name"] for c in q0["columns"]]
        assert "total_amount" in q_col_names, q_col_names
        assert "approval_comment" in q_col_names, q_col_names

        # P1-2A: Secondary master entities MUST NOT mount DocOpsService.revise_doc; OrderDoc MUST keep it!
        for ent, pk_f, pk_v in (("PartnerMaster", "partner_id", "PT-1"), ("HubMaster", "hub_id", "HB-1")):
            det = srv.call_tool("query_objects", {"session_id": sid, "entity": ent, "where": {pk_f: pk_v}, "limit": 1})
            acts = [a["action"] for a in det["data"]["card"]["payload"].get("available_actions") or []]
            assert "DocOpsService.revise_doc" not in acts, f"revise_doc leaked onto {ent}: {acts}"
        doc_det = srv.call_tool("query_objects", {"session_id": sid, "entity": "OrderDoc", "where": {"doc_id": "DOC-1"}, "limit": 1})
        doc_acts = [a["action"] for a in doc_det["data"]["card"]["payload"].get("available_actions") or []]
        assert "DocOpsService.revise_doc" in doc_acts, doc_acts

        # P1-2B: Child line follow-ref label skips remark & includes limit=1, jumping cleanly to OrderDoc detail
        line_det = srv.call_tool("query_objects", {"session_id": sid, "entity": "OrderDocLine", "where": {"line_id": "LN-1"}, "limit": 1})
        follow = next(i for i in line_det["data"]["card"]["interactions"] if i["id"] == "follow_doc_id_DOC-1")
        assert "很长一段常规业务备注" not in follow["label"], f"remark polluted follow label: {follow['label']}"
        assert follow["execution"]["params"].get("limit") == 1
        jumped = srv.call_tool(follow["execution"]["tool"], follow["execution"]["params"])
        assert jumped["ok"] is True
        assert jumped["data"]["card"]["payload"]["view"] == "detail"
        assert jumped["data"]["card"]["payload"]["primary_key"] == "DOC-1"

        # P1-1: Sandbox dry_run_preview with staged_outbox clarifies non-external-write in subtitle
        sb = srv.call_tool(
            "open_session",
            {"runtime_module": str(rt_file), "db_path": str(db_path), "role": "OperatorRole", "mode": "sandbox", "emit_cards": True},
        )
        sb_sid = sb["data"]["session_id"]
        dr = srv.call_tool("dry_run_action", {"session_id": sb_sid, "action": "DocOpsService.push_to_ext", "params": {"doc_id": "DOC-1"}})
        assert dr["ok"] is True, dr
        assert "不会向真实外部系统写入" in dr["data"]["card"]["subtitle"]
        assert "自动熔断" in dr["data"]["card"]["subtitle"]
        p_sb = dr["data"]["card"]["payload"]
        com_sb = srv.call_tool(
            "invoke_action",
            {
                "session_id": sb_sid,
                "action": "DocOpsService.push_to_ext",
                "params": {"doc_id": "DOC-1"},
                "expected_params_hash": p_sb["params_hash"],
                "expected_diff_hash": p_sb["diff_hash"],
            },
        )
        assert com_sb["ok"] is True, com_sb
        ob_list = com_sb["data"]["card"]["payload"].get("staged_outbox") or []
        assert len(ob_list) == 1
        assert ob_list[0].get("outbox_status") == "SANDBOX_INTERCEPTED"
    finally:
        srv.session_manager.close_all()


def test_scenario4_m2_p0_surface_guard_default_param_forms_master_fsm_onboarding_and_wide_table(tmp_path: Path) -> None:
    """Pure-M2 anonymous ratchets for Scenario 4 (1 P0 + 4 P1):
    - P0: production mode blocks society_overview/instantiate_world/open_society_world; public/mailbox sessions blocked from instantiate/role escalation;
    - P1-1: all-default create & row-update actions mark has_editable_params=True / is_creation=True so UI NEVER auto-submits silently;
    - P1-3A: onboarding exits as soon as ANY visible entity (master/document/ledger) has >=1 record (even when ledger is still 0);
    - P1-3B: actionable non-terminal master entity FSM rows (e.g. PENDING_APPROVAL) surface in approver's active_queues;
    - P1-4: wide entity tables (>8 cols) automatically hoist key Decimal monetary columns into first screen right after PK/status/subject.
    """
    dom_file = tmp_path / "sd_m2_ratchet_domain.py"
    dom_file.write_text(
        '''from __future__ import annotations
from decimal import Decimal
from openontology.dsl import Entity, Ontology, Ref, Role, Service, TxContext, action, field, op

onto = Ontology("anon_policy_wide", description="匿名策略宽表与主档审批域")


@onto.entity(kind="master")
class ControlPolicy(Entity):
    """控制策略参数"""
    policy_id: str = field(primary_key=True, description="策略编号")
    max_pct: Decimal = field(default=Decimal("15.0"), description="上限比例")
    grace_days: int = field(default=7, description="宽限天数")


@onto.entity(kind="master")
class AccountMaster(Entity):
    """往来主体档案"""
    __transitions__ = {
        "PENDING_APPROVAL": ("ACTIVE", "REJECTED"),
        "ACTIVE": ("FROZEN", "ARCHIVED"),
        "FROZEN": ("ACTIVE",),
        "REJECTED": (),
        "ARCHIVED": (),
    }
    __state_labels__ = {"PENDING_APPROVAL": "待核定", "ACTIVE": "已生效", "FROZEN": "已冻结", "REJECTED": "已驳回", "ARCHIVED": "已归档"}
    acct_id: str = field(primary_key=True, description="主体编号")
    acct_name: str = field(description="主体名称")
    status: str = field(default="PENDING_APPROVAL", description="档案状态")

    @action(roles=("ApproverRole",), description="核准生效")
    def approve_account(self, tx: TxContext) -> str:
        if self.status != "PENDING_APPROVAL":
            raise ValueError("仅待核定主体可核准")
        self.status = "ACTIVE"
        return self.acct_id


@onto.entity(kind="ledger")
class CashLedger(Entity):
    """资金台账"""
    ledger_id: str = field(primary_key=True, description="台账编号")
    balance: Decimal = field(default=Decimal("0.00"), description="账面余额")


@onto.entity(kind="document")
class WideVoucher(Entity):
    """宽表业务单据"""
    voucher_id: str = field(primary_key=True, description="单据编号")
    org_code: str = field(default="ORG-1", description="组织代码")
    acct_id: Ref[AccountMaster] = field(description="往来主体")
    ref_doc_a: str = field(default="", description="关联号A")
    ref_doc_b: str = field(default="", description="关联号B")
    ref_doc_c: str = field(default="", description="关联号C")
    ref_doc_d: str = field(default="", description="关联号D")
    ref_doc_e: str = field(default="", description="关联号E")
    ref_doc_f: str = field(default="", description="关联号F")
    total_gross_amount: Decimal = field(default=Decimal("0.00"), description="含税总额")
    open_balance_amount: Decimal = field(default=Decimal("0.00"), description="未核销金额")
    status: str = field(default="open", description="单据状态")


@onto.service
class PolicyAndPublicSvc(Service):
    """策略与公开服务"""

    @op(roles=("StewardRole",), description="创建控制策略")
    def create_policy(
        self,
        tx: TxContext,
        max_pct: Decimal = Decimal("15.0"),
        grace_days: int = 7,
    ) -> str:
        pid = tx.generate_id(ControlPolicy, prefix="POL-")
        tx.add(ControlPolicy(policy_id=pid, max_pct=max_pct, grace_days=grace_days))
        return pid

    @op(roles=("StewardRole",), description="调整控制策略")
    def update_policy(
        self,
        tx: TxContext,
        policy_id: Ref[ControlPolicy],
        max_pct: Decimal = Decimal("15.0"),
        grace_days: int = 7,
    ) -> str:
        p = tx.require(ControlPolicy, policy_id)
        p.max_pct = max_pct
        p.grace_days = grace_days
        return policy_id

@onto.service
class PublicLookupSvc(Service):
    """对外公开服务"""
    public = True

    @op(readonly=True, description="公开查询")
    def public_lookup(self, tx: TxContext, code: str) -> dict:
        return {"code": code}


@onto.action(roles=("admin",), description="种子数据")
def seed_s4(tx: TxContext) -> str:
    tx.add(ControlPolicy(policy_id="POL-001", max_pct=Decimal("10.0"), grace_days=5))
    tx.add(AccountMaster(acct_id="AC-1", acct_name="待审伙伴", status="PENDING_APPROVAL"))
    tx.add(AccountMaster(acct_id="AC-2", acct_name="正常伙伴", status="ACTIVE"))
    tx.add(WideVoucher(voucher_id="V-1", acct_id="AC-2", total_gross_amount=Decimal("8800.00"), open_balance_amount=Decimal("2200.00")))
    return "ok"


@onto.role
class StewardRole(Role):
    """主档与策略专员"""
    entities = (ControlPolicy, AccountMaster, CashLedger, WideVoucher)
    allowed_actions = ("PolicyAndPublicSvc.create_policy", "PolicyAndPublicSvc.update_policy")


@onto.role
class ApproverRole(Role):
    """合规复核专员"""
    entities = (AccountMaster, CashLedger)
    allowed_actions = ("AccountMaster.approve_account",)
''',
        encoding="utf-8",
    )
    rt_file = tmp_path / "sd_m2_ratchet_runtime.py"
    rt_file.write_text(
        f'''from __future__ import annotations
import importlib.util
from pathlib import Path
from typing import Any
from openontology.runtime import OntologyRuntime

_spec = importlib.util.spec_from_file_location("_anon_s4_dom", {str(dom_file)!r})
assert _spec and _spec.loader
_dom = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_dom)
onto = _dom.onto


def build_runtime(*, db_url: str | None = None, db_path: str | Path | None = None, **kwargs: Any) -> OntologyRuntime:
    eff_url = db_url or (f"sqlite:///{{db_path}}" if db_path else "sqlite:///:memory:")
    return OntologyRuntime(onto, db_url=eff_url)
''',
        encoding="utf-8",
    )
    db_path = tmp_path / "s4_ratchet.sqlite3"
    import importlib.util
    from openontology.runtime.security import Actor

    spec = importlib.util.spec_from_file_location("_s4_rt_seed", str(rt_file))
    assert spec and spec.loader
    rt_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rt_mod)
    rt = rt_mod.build_runtime(db_path=db_path)
    try:
        rt.osdk(Actor(actor_id="system:seed", role="admin")).actions.invoke("seed_s4")
    finally:
        rt.close()

    # P0 Backend guard: production mode forbids society_overview / instantiate_world / open_society_world
    prod_srv = create_m0_mcp_server(allow_admin=False, switcher_mode="production", session_store_path=tmp_path / "prod_s4.json")
    try:
        for op_name in ("society_overview", "list_ontology_registry", "instantiate_world", "open_society_world"):
            res = prod_srv.call_tool("world_ops", {"op": op_name})
            assert res["ok"] is False, f"production mode must forbid {op_name}: {res}"
            assert res.get("error") == "SOCIETY_OPS_FORBIDDEN_IN_PRODUCTION"
    finally:
        prod_srv.session_manager.close_all()

    srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "dir_s4.json")
    try:
        # P0 Backend guard: public session blocked from instantiate_world & escalating to internal role
        pub = srv.call_tool(
            "open_session",
            {"runtime_module": str(rt_file), "db_path": str(db_path), "surface": "public", "role": "__public__", "mode": "live", "emit_cards": True},
        )
        assert pub["ok"] is True, pub
        pub_sid = pub["data"]["session_id"]
        esc = srv.call_tool("world_ops", {"session_id": pub_sid, "op": "instantiate_world", "ontology_ids": ["anon_policy_wide"]})
        assert esc["ok"] is False and esc.get("error") == "SURFACE_PRIVILEGE_FORBIDDEN"
        esc2 = srv.call_tool("world_ops", {"session_id": pub_sid, "op": "open_society_world", "instance_id": "x", "surface": "role"})
        assert esc2["ok"] is False and esc2.get("error") == "SURFACE_PRIVILEGE_FORBIDDEN"

        # Steward session
        st = srv.call_tool(
            "open_session",
            {"runtime_module": str(rt_file), "db_path": str(db_path), "role": "StewardRole", "mode": "live", "emit_cards": True},
        )
        assert st["ok"] is True, st
        st_sid = st["data"]["session_id"]
        st_dash = st["data"]["card"]["payload"]["dashboard"]

        # P1-3A: Even though CashLedger has 0 rows, onboarding MUST be None because master/document entities are non-empty!
        assert st_dash["onboarding"] is None, f"Onboarding must exit once master/document entities exist: {st_dash['onboarding']}"

        # P1-1: All-default create_policy & update_policy MUST set has_editable_params=True & is_creation=True
        pol_tbl = srv.call_tool("query_objects", {"session_id": st_sid, "entity": "ControlPolicy", "limit": 20, "view_mode": "table"})
        c_act = next(a for a in pol_tbl["data"]["card"]["payload"]["create_actions"] if a["action"] == "PolicyAndPublicSvc.create_policy")
        assert c_act["is_creation"] is True
        assert c_act["has_editable_params"] is True
        r_act = next(a for a in pol_tbl["data"]["card"]["payload"]["row_actions"]["POL-001"] if a["action"] == "PolicyAndPublicSvc.update_policy")
        assert r_act["has_editable_params"] is True

        # P1-4: Wide table (>8 cols) hoists total_gross_amount & open_balance_amount into first 6 columns!
        wide_tbl = srv.call_tool("query_objects", {"session_id": st_sid, "entity": "WideVoucher", "limit": 20, "view_mode": "table"})
        w_cols = [c["name"] for c in wide_tbl["data"]["card"]["payload"]["columns"]]
        assert w_cols.index("voucher_id") == 0
        assert w_cols.index("status") == 1
        assert w_cols.index("total_gross_amount") <= 5, f"Monetary total column not hoisted: {w_cols}"
        assert w_cols.index("open_balance_amount") <= 5, f"Open balance column not hoisted: {w_cols}"

        # P1-3B: Approver session sees pending-approval AccountMaster AC-1 (and NOT steady-state ACTIVE AC-2!) in active_queues!
        ap = srv.call_tool(
            "open_session",
            {"runtime_module": str(rt_file), "db_path": str(db_path), "role": "ApproverRole", "mode": "live", "emit_cards": True},
        )
        assert ap["ok"] is True, ap
        ap_dash = ap["data"]["card"]["payload"]["dashboard"]
        assert ap_dash["total_live_docs"] == 1
        assert len(ap_dash["active_queues"]) == 1
        assert ap_dash["active_queues"][0]["entity"] == "AccountMaster"
        assert [r["acct_id"] for r in ap_dash["active_queues"][0]["rows"]] == ["AC-1"]
    finally:
        srv.session_manager.close_all()
