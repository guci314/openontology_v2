"""Metamodel-Driven Situation-First Workbench Backend Regression Suite (100% Pure M2).

Verifies all 5 requirements of the Situation-First Workbench using an anonymous M1 fixture ontology
(zero industry hardcoding, zero examples/ dependencies):
1. Semantic action button styling: normal cross-world emit_service_call writes keep requires_confirm=True
   while rendering in calm ``primary`` style; destructive / explicit-confirm / negative-terminal actions
   render in ``danger`` style.
2. Empty-world First-Time Onboarding Guide Card: when all ``ledger`` entities are empty, the dashboard
   emits ``onboarding`` with zero-empty-Ref-dependency bootstrap actions and empty ``kpi_strip``.
3. Ledger KPI Metric Strip: once ledger records exist, ``onboarding`` yields to formatted Decimal/int
   ``kpi_strip`` metrics plus live active document count.
4. Left sidebar navigation strictly grouped by ``Entity.kind`` (``document``, ``ledger``, ``master``)
   plus ``has_inbox_nav``.
5. Central live non-terminal ``document`` queues with Action-in-Row (matching ``Ref.where``, single
   ``Ref[Entity]``, and Entity ``@action`` with PK prefill & ``has_extra_required``), de-duplication
   of row-bound mutators out of ``primary_actions``, and ``query_objects(..., view_mode="table")``
   returning both ``row_actions`` and ``create_actions`` on ``document`` and ``master`` tables.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

from openontology.mcp.m0_tools import create_m0_mcp_server


def _write_situation_fixture_module(tmp_path: Path) -> Path:
    mod_file = tmp_path / "sit_wb_fixture.py"
    mod_file.write_text(
        '''from __future__ import annotations
from decimal import Decimal
from openontology.dsl import (
    Entity,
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
    readonly,
    sop,
)
from openontology.runtime import OntologyRuntime, ServiceAdapter

onto = Ontology("sit_wb_fixture", description="通用情景工作台测试域")


@onto.service_interface
class ExternalRelay(ServiceInterface):
    """外部协作通道"""

    @op(description="推送常规通知")
    def notify_progress(self, doc_id: str) -> dict:
        ...


@onto.entity(kind="ledger")
class CoreLedger(Entity):
    """核心经营台账"""

    ledger_id: str = field(primary_key=True, description="台账编号")
    cash_balance: Decimal = field(default=Decimal("0.00"), description="可用资金余额（元）")
    active_quota: int = field(default=10, description="可用配额数量")
    secret_pin: str = field(default="998877", masked=True, description="保密校验码")
    status: str = field(default="active", description="台账状态")


@onto.entity(kind="master")
class MasterCatalog(Entity):
    """基础目录配置"""

    __transitions__ = {"active": ("disabled",), "disabled": ()}
    __state_labels__ = {"active": "启用中", "disabled": "已停用"}

    catalog_id: str = field(primary_key=True, description="目录编号")
    title: str = field(description="目录名称")
    unit_rate: Decimal = field(default=Decimal("10.00"), description="标准费率（元）")
    status: str = field(default="active", description="启用状态")

    @action(roles=("OpsLead",), description="停用目录项")
    def deactivate_catalog(self, tx: TxContext) -> str:
        if self.status != "active":
            raise ValueError("仅启用中目录可停用")
        self.status = "disabled"
        return self.catalog_id


@onto.entity(kind="document")
class LiveRecord(Entity):
    """日常业务单据"""

    __transitions__ = {
        "queued": ("processing", "cancelled"),
        "processing": ("completed", "cancelled"),
        "completed": ("refunded",),
        "refunded": (),
        "cancelled": (),
    }
    __state_labels__ = {
        "queued": "待受理",
        "processing": "处理中",
        "completed": "已完成",
        "refunded": "已退款",
        "cancelled": "已取消",
    }

    record_id: str = field(primary_key=True, description="单据编号")
    catalog_id: Ref[MasterCatalog] = field(description="关联目录")
    amount: Decimal = field(default=Decimal("100.00"), description="单据金额（元）")
    note: str = field(default="", description="处理备注")
    status: str = field(default="queued", description="处理状态")

    @action(roles=("OpsLead",), description="取消单据")
    def cancel_record(self, tx: TxContext, reason: str) -> str:
        if self.status not in ("queued", "processing"):
            raise ValueError("当前状态不可取消")
        self.note = reason
        self.status = "cancelled"
        return self.record_id


@onto.service
class OperationsService(Service):
    """日常核心业务服务"""

    @op(roles=("OpsLead",), description="初始化经营台账")
    def init_ledger(self, tx: TxContext, ledger_id: str, initial_cash: Decimal) -> str:
        tx.add(CoreLedger(ledger_id=ledger_id, cash_balance=initial_cash, active_quota=25))
        # Seed a default master catalog inside loop (MUST NOT hijack MasterCatalog table's [+ 新增] button!)
        for idx in range(1):
            tx.add(MasterCatalog(catalog_id=f"SEED-{idx}", title="默认目录项", unit_rate=Decimal("10.00")))
        return ledger_id

    @op(roles=("OpsLead",), description="新增目录项")
    def add_catalog(self, tx: TxContext, catalog_id: str, title: str, unit_rate: Decimal) -> str:
        # Variable assignment before tx.add(item) MUST still be detected as MasterCatalog creator!
        item = MasterCatalog(catalog_id=catalog_id, title=title, unit_rate=unit_rate)
        tx.add(item)
        return catalog_id

    @op(roles=("OpsLead",), description="新建业务单据")
    def create_record(
        self,
        tx: TxContext,
        record_id: str,
        catalog_id: Ref.where(MasterCatalog, status="active"),
        amount: Decimal,
    ) -> str:
        tx.add(LiveRecord(record_id=record_id, catalog_id=catalog_id, amount=amount))
        return record_id

    @op(
        roles=("OpsLead",),
        requires_confirm=True,
        description="开始受理并同步外部：冻结对应额度至在途清算，仅对端明确拒收才退回或退款",
    )
    def start_processing(
        self,
        tx: TxContext,
        record_id: Ref.where(LiveRecord, status="queued"),
    ) -> str:
        rec = tx.get(LiveRecord, record_id)
        if rec is None:
            raise ValueError("单据不存在")
        rec.status = "processing"
        tx.emit_service_call(ExternalRelay, "notify_progress", params={"doc_id": record_id})
        return record_id

    @op(roles=("OpsLead",), description="验收完结单据")
    def complete_record(
        self,
        tx: TxContext,
        record_id: Ref.where(LiveRecord, status="processing"),
        summary: str,
    ) -> str:
        rec = tx.get(LiveRecord, record_id)
        if rec is None:
            raise ValueError("单据不存在")
        rec.note = summary
        rec.status = "completed"
        return record_id

    @readonly
    @op(roles=("OpsLead",), description="查询台账汇总")
    def ledger_summary(self, rx) -> dict:
        """查询台账汇总"""
        ledgers = list(rx.query(CoreLedger))
        return {"ledger_count": len(ledgers)}


@onto.role
class OpsLead(Role):
    """日常主管"""

    allowed_entities = (CoreLedger, MasterCatalog, LiveRecord, WorkItem)
    allowed_actions = (
        "OperationsService.init_ledger",
        "OperationsService.add_catalog",
        "OperationsService.create_record",
        "OperationsService.start_processing",
        "OperationsService.complete_record",
        "OperationsService.ledger_summary",
        "MasterCatalog.deactivate_catalog",
        "LiveRecord.cancel_record",
        "WorkItem.claim",
        "WorkItem.complete",
        "WorkItem.reject",
    )

    @sop(trigger="日常办理规程")
    def daily_rule(self) -> str:
        return "先完成经营台账初始化，再逐笔处理活态单据。"


class _DummyRelayImpl:
    def notify_progress(self, doc_id: str) -> dict:
        return {"ack": doc_id}


def build_runtime(*, db_url: str | None = None, db_path: str | Path | None = None, **kwargs: Any) -> OntologyRuntime:
    eff_url = db_url or (f"sqlite:///{db_path}" if db_path else "sqlite:///:memory:")
    rt = OntologyRuntime(onto, db_url=eff_url)
    rt.bind("ExternalRelay", ServiceAdapter(_DummyRelayImpl()))
    return rt
''',
        encoding="utf-8",
    )
    return mod_file


def test_situation_workbench_onboarding_kpi_queues_action_in_row_and_semantic_styles(tmp_path: Path) -> None:
    mod_file = _write_situation_fixture_module(tmp_path)
    db_path = tmp_path / "sit_wb.db"
    srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "sessions.json")

    opened = srv.call_tool(
        "open_session",
        {
            "runtime_module": str(mod_file),
            "db_path": str(db_path),
            "role": "OpsLead",
            "mode": "live",
            "emit_cards": True,
        },
    )
    assert opened["ok"] is True, opened
    odata = opened["data"]
    sid = odata["session_id"]

    # 1. Empty world -> Onboarding active, KPI strip empty, Entity.kind nav groups present
    role_card = odata["card"]
    dash = role_card["payload"]["dashboard"]
    assert dash["onboarding"] is not None
    ob_actions = [a["name"] for a in dash["onboarding"]["actions"]]
    assert "OperationsService.init_ledger" in ob_actions
    assert "OperationsService.add_catalog" in ob_actions
    # create_record depends on empty MasterCatalog -> MUST NOT pollute bootstrap actions
    assert "OperationsService.create_record" not in ob_actions
    assert dash["kpi_strip"] == []
    assert dash["active_queues"] == []

    nav_by_key = {g["key"]: g for g in dash["nav_groups"]}
    assert [i["entity"] for i in nav_by_key["document"]["items"]] == ["LiveRecord"]
    assert [i["entity"] for i in nav_by_key["ledger"]["items"]] == ["CoreLedger"]
    assert [i["entity"] for i in nav_by_key["master"]["items"]] == ["MasterCatalog"]
    assert dash["has_inbox_nav"] is True

    # Semantic style check on write_ops:
    # start_processing emits an outbox call -> requires_confirm=True, style MUST be "primary" (NOT red "danger")!
    write_ops = {op["name"]: op for op in role_card["payload"]["shortcuts"]["write_ops"]}
    assert write_ops["OperationsService.start_processing"]["requires_confirm"] is True
    assert write_ops["OperationsService.start_processing"]["style"] == "primary"

    # 2. Initialize CoreLedger + MasterCatalog + 2 LiveRecords (one queued, one processing) + 1 completed
    def _commit(action: str, params: dict[str, Any]) -> None:
        dr = srv.call_tool("dry_run_action", {"session_id": sid, "action": action, "params": params})
        assert dr["ok"] is True, dr
        ddata = dr["data"]
        dpay = (ddata.get("card") or {}).get("payload") or ddata
        res = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid,
                "action": action,
                "params": params,
                "expected_params_hash": ddata.get("params_hash") or dpay["params_hash"],
                "expected_diff_hash": ddata.get("diff_hash") or dpay["diff_hash"],
            },
        )
        assert res["ok"] is True, res

    _commit("OperationsService.init_ledger", {"ledger_id": "LED-01", "initial_cash": "12500.50"})
    _commit("OperationsService.add_catalog", {"catalog_id": "CAT-01", "title": "标准工位", "unit_rate": "88.00"})
    _commit("OperationsService.create_record", {"record_id": "REC-1", "catalog_id": "CAT-01", "amount": "320.00"})
    _commit("OperationsService.create_record", {"record_id": "REC-2", "catalog_id": "CAT-01", "amount": "540.00"})
    _commit("OperationsService.start_processing", {"record_id": "REC-2"})
    _commit("OperationsService.create_record", {"record_id": "REC-3", "catalog_id": "CAT-01", "amount": "110.00"})
    _commit("OperationsService.start_processing", {"record_id": "REC-3"})
    _commit("OperationsService.complete_record", {"record_id": "REC-3", "summary": "已完成归档"})

    # 3. Refresh Role dashboard -> Onboarding vanishes, Ledger KPI strip populates (without masked secret_pin!),
    #    active_queues contains ONLY non-terminal REC-1 & REC-2 with accurate Action-in-Row!
    hb = srv.call_tool("get_role_handbook", {"session_id": sid})
    assert hb["ok"] is True, hb
    dash2 = hb["data"]["card"]["payload"]["dashboard"]
    assert dash2["onboarding"] is None

    kpi_labels = [k["label"] for k in dash2["kpi_strip"]]
    assert any("可用资金余额" in lbl for lbl in kpi_labels)
    assert any("可用配额数量" in lbl for lbl in kpi_labels)
    assert not any("保密" in lbl for lbl in kpi_labels), "masked ledger field must never appear in KPI strip"
    money_kpi = next(k for k in dash2["kpi_strip"] if "可用资金余额" in k["label"])
    assert money_kpi["formatted_value"] == "¥12,500.50"
    active_kpi = next(k for k in dash2["kpi_strip"] if k["kind"] == "active_count")
    assert active_kpi["value"] == "2"

    assert len(dash2["active_queues"]) == 1
    q = dash2["active_queues"][0]
    assert q["entity"] == "LiveRecord"
    assert q["total_live"] == 2
    row_pks = {r["record_id"] for r in q["rows"]}
    assert row_pks == {"REC-1", "REC-2"}  # completed REC-3 excluded from active queue!

    # Action-in-Row verification for queued REC-1 vs processing REC-2
    r1_acts = {a["action"]: a for a in q["row_actions"]["REC-1"]}
    assert "OperationsService.start_processing" in r1_acts
    assert "OperationsService.complete_record" not in r1_acts
    assert r1_acts["OperationsService.start_processing"]["style"] == "primary"
    assert r1_acts["OperationsService.start_processing"]["requires_confirm"] is True
    assert r1_acts["OperationsService.start_processing"]["has_extra_required"] is False
    assert r1_acts["OperationsService.start_processing"]["prefill"] == {"record_id": "REC-1"}
    assert "LiveRecord.cancel_record" in r1_acts
    assert r1_acts["LiveRecord.cancel_record"]["style"] == "danger"
    assert r1_acts["LiveRecord.cancel_record"]["has_extra_required"] is True

    r2_acts = {a["action"]: a for a in q["row_actions"]["REC-2"]}
    assert "OperationsService.complete_record" in r2_acts
    assert "OperationsService.start_processing" not in r2_acts
    assert r2_acts["OperationsService.complete_record"]["style"] == "primary"
    assert r2_acts["OperationsService.complete_record"]["has_extra_required"] is True
    assert r2_acts["OperationsService.complete_record"]["prefill"] == {"record_id": "REC-2"}

    # Home screen de-duplication: row-bound actions MUST NOT clutter primary_actions or other_write_actions
    home_top_names = {a["name"] for a in dash2["primary_actions"]} | {a["name"] for a in dash2["other_write_actions"]}
    assert "OperationsService.start_processing" not in home_top_names
    assert "OperationsService.complete_record" not in home_top_names
    assert "LiveRecord.cancel_record" not in home_top_names
    assert "MasterCatalog.deactivate_catalog" not in home_top_names
    assert "OperationsService.create_record" in {a["name"] for a in dash2["primary_actions"]}
    assert any(ro["operation"] == "ledger_summary" for ro in dash2["secondary_readonly"])

    # 4. Entity table view (document & master) exposes both create_actions and row_actions
    doc_tbl = srv.call_tool(
        "query_objects",
        {"session_id": sid, "entity": "LiveRecord", "limit": 20, "view_mode": "table"},
    )
    assert doc_tbl["ok"] is True, doc_tbl
    dp = doc_tbl["data"]["card"]["payload"]
    assert any(a["action"] == "OperationsService.create_record" for a in dp["create_actions"])
    assert "REC-1" in dp["row_actions"]
    assert "REC-2" in dp["row_actions"]
    assert "REC-3" not in dp["row_actions"]  # terminal completed record has zero mutator buttons!

    master_tbl = srv.call_tool(
        "query_objects",
        {"session_id": sid, "entity": "MasterCatalog", "limit": 20, "view_mode": "table"},
    )
    assert master_tbl["ok"] is True, master_tbl
    mp = master_tbl["data"]["card"]["payload"]
    # Round-1 P1 ratchet: MasterCatalog table MUST show add_catalog (variable assignment) and NEVER init_ledger (loop seeder)!
    master_create_names = [a["action"] for a in mp["create_actions"]]
    assert "OperationsService.add_catalog" in master_create_names
    assert "OperationsService.init_ledger" not in master_create_names
    assert any(a["action"] == "MasterCatalog.deactivate_catalog" and a["style"] == "danger" for a in mp["row_actions"]["CAT-01"])

    # Round-1 P1 ratchet: Service form for requires_confirm=True forward cross-world op keeps target.style == "primary"
    form_res = srv.call_tool(
        "dry_run_action",
        {"session_id": sid, "action": "OperationsService.start_processing", "params": {"record_id": "REC-1"}, "form_only": True},
    )
    assert form_res["ok"] is True, form_res
    fp = form_res["data"]["card"]["payload"]
    assert fp["requires_confirm"] is True
    assert fp["target"]["style"] == "primary"

    # Round-1 P2 ratchet: both get_workbench_focus and open_m0_workbench preserve role_dashboard_meta across non-role cards (survives F5 / DSH remount)
    focus_res = srv.call_tool("get_workbench_focus", {"session_id": sid})
    assert focus_res["ok"] is True, focus_res
    assert focus_res["data"].get("role_dashboard_meta") is not None
    assert focus_res["data"]["role_dashboard_meta"]["dashboard"]["world_display_name"] != ""
    wb_res = srv.call_tool("open_m0_workbench", {"session_id": sid})
    assert wb_res["ok"] is True, wb_res
    assert wb_res["data"].get("role_dashboard_meta") is not None
    assert wb_res["data"]["role_dashboard_meta"]["dashboard"]["world_display_name"] != ""


def test_kpi_compile_time_hard_gates() -> None:
    """Compile-time hard gates for @op(readonly=True, kpi=True) on Service & ServiceInterface."""
    import pytest
    from openontology.dsl import Entity, Ontology, ReadContext, Service, ServiceInterface, TxContext, field, op
    from openontology.errors import GovernanceViolationError

    # 1. kpi=True without readonly=True -> KPI_MUST_BE_READONLY
    onto1 = Ontology("kpi_gate1")
    with pytest.raises(GovernanceViolationError) as ei1:
        @onto1.service
        class BadMutatingKpi(Service):
            @op(kpi=True, description="非法写KPI")
            def mutate_kpi(self, tx: TxContext) -> int:
                return 1
    assert ei1.value.code == "KPI_MUST_BE_READONLY"

    # 2. kpi=True with required business parameter -> KPI_MUST_BE_ZERO_ARG
    onto2 = Ontology("kpi_gate2")
    with pytest.raises(GovernanceViolationError) as ei2:
        @onto2.service
        class BadArgKpi(Service):
            @op(readonly=True, kpi=True, description="带必填参KPI")
            def by_region(self, ctx: ReadContext, region: str) -> int:
                return 0
    assert ei2.value.code == "KPI_MUST_BE_ZERO_ARG"

    # 3. kpi=True on external ServiceInterface -> KPI_FORBIDDEN_ON_EXTERNAL_INTERFACE
    onto3 = Ontology("kpi_gate3")
    with pytest.raises(GovernanceViolationError) as ei3:
        @onto3.service_interface
        class ExternalMetrics(ServiceInterface):
            @op(readonly=True, kpi=True, description="禁止外部RPC当KPI")
            def fetch_remote(self) -> int:
                ...
    assert ei3.value.code == "KPI_FORBIDDEN_ON_EXTERNAL_INTERFACE"

    # 4. Valid kpi=True (with Entity class normalized to str & optional default param allowed)
    onto4 = Ontology("kpi_gate4")

    @onto4.entity(kind="document")
    class SampleDoc(Entity):
        doc_id: str = field(primary_key=True, description="编号")

    @onto4.service
    class ValidKpiSvc(Service):
        @op(readonly=True, kpi=True, kpi_unit="元", kpi_entity=SampleDoc, description="累计金额")
        def total_amt(self, ctx: ReadContext, window_days: int = 7) -> Decimal:
            return Decimal("0.00")

    mspec = onto4.services["ValidKpiSvc"].operations["total_amt"]
    assert mspec.kpi is True
    assert mspec.kpi_unit == "元"
    assert mspec.kpi_entity == "SampleDoc"


def test_declared_kpi_priority_rls_rbac_dedup_onboarding_and_ledger_fallback(tmp_path: Path) -> None:
    """Verify explicit @op(readonly=True, kpi=True) end-to-end:
    - Empty world keeps onboarding card;
    - Once data exists, explicit KPI strip overrides automatic ledger extraction;
    - ReadContext strictly enforces multi-tenant RLS isolation (east vs west directors see isolated numbers);
    - Unauthorized role does not see restricted KPIs and gracefully falls back to ledger KPIs;
    - Crashing KPI method degrades gracefully without breaking sibling KPIs;
    - kpi=True methods are de-duplicated from secondary_readonly & shortcuts.readonly_ops.
    """
    mod_file = tmp_path / "kpi_wb_fixture.py"
    mod_file.write_text(
        '''from __future__ import annotations
from decimal import Decimal
from pathlib import Path
from typing import Any
from openontology.dsl import Entity, Ontology, ReadContext, Role, Service, TxContext, field, op
from openontology.runtime import OntologyRuntime

onto = Ontology("kpi_wb_fixture", description="显式KPI验证域")


@onto.entity(kind="ledger")
class RegionLedger(Entity):
    """区域台账"""
    ledger_id: str = field(primary_key=True, description="台账编号")
    region: str = field(rls_tag=True, description="所属大区")
    reserve_cash: Decimal = field(default=Decimal("0.00"), description="备用金余额")


@onto.entity(kind="document")
class RegionCase(Entity):
    """区域业务单"""
    __transitions__ = {"open": ("done",), "done": ()}
    case_id: str = field(primary_key=True, description="单号")
    region: str = field(rls_tag=True, description="所属大区")
    amount: Decimal = field(default=Decimal("0.00"), description="金额")
    status: str = field(default="open", description="状态")


@onto.service
class MetricsService(Service):
    """区域业务与指标服务"""

    @op(roles=("DirectorRole",), description="初始化区域台账")
    def seed_ledger(self, tx: TxContext, ledger_id: str, region: str, reserve_cash: Decimal) -> str:
        tx.add(RegionLedger(ledger_id=ledger_id, region=region, reserve_cash=reserve_cash))
        return ledger_id

    @op(roles=("DirectorRole",), description="新建区域单据")
    def create_case(self, tx: TxContext, case_id: str, region: str, amount: Decimal, status: str = "open") -> str:
        tx.add(RegionCase(case_id=case_id, region=region, amount=amount, status=status))
        return case_id

    @op(readonly=True, kpi=True, kpi_unit="元", kpi_entity=RegionCase, roles=("DirectorRole",), description="累计单据金额：按当前大区实时汇总")
    def total_case_amount(self, ctx: ReadContext) -> Decimal:
        return sum((c.amount for c in ctx.query(RegionCase)), Decimal("0.00"))

    @op(readonly=True, kpi=True, kpi_unit="单", kpi_entity=RegionCase, roles=("DirectorRole",), description="总单据数")
    def total_case_count(self, ctx: ReadContext) -> int:
        return len(ctx.query(RegionCase))

    @op(readonly=True, kpi=True, kpi_unit="%", roles=("DirectorRole",), description="完结率")
    def completion_rate(self, ctx: ReadContext) -> Decimal:
        rows = ctx.query(RegionCase)
        if not rows:
            return Decimal("0")
        done = sum(1 for r in rows if r.status == "done")
        return (Decimal(done) * Decimal("100")) / Decimal(len(rows))

    @op(readonly=True, kpi=True, roles=("DirectorRole",), description="故障容错指标")
    def broken_kpi(self, ctx: ReadContext) -> int:
        raise RuntimeError("simulated transient kpi error")

    @op(readonly=True, roles=("DirectorRole",), description="常规手工统计查询")
    def manual_report(self, ctx: ReadContext) -> dict:
        return {"count": len(ctx.query(RegionCase))}


@onto.role
class DirectorRole(Role):
    """区域主管"""
    allowed_entities = (RegionLedger, RegionCase)
    allowed_actions = (
        "MetricsService.seed_ledger",
        "MetricsService.create_case",
        "MetricsService.total_case_amount",
        "MetricsService.total_case_count",
        "MetricsService.completion_rate",
        "MetricsService.broken_kpi",
        "MetricsService.manual_report",
    )


@onto.role
class ViewerRole(Role):
    """只读观察员"""
    allowed_entities = (RegionLedger, RegionCase)
    allowed_actions = ()


def build_runtime(*, db_url: str | None = None, db_path: str | Path | None = None, **kwargs: Any) -> OntologyRuntime:
    eff_url = db_url or (f"sqlite:///{db_path}" if db_path else "sqlite:///:memory:")
    return OntologyRuntime(onto, db_url=eff_url)
''',
        encoding="utf-8",
    )

    db_path = tmp_path / "kpi_wb.db"
    srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "kpi_sessions.json")
    try:
        # 1. Empty world: Director sees onboarding card and empty kpi_strip
        s_east = srv.call_tool(
            "open_session",
            {
                "runtime_module": str(mod_file),
                "db_path": str(db_path),
                "role": "DirectorRole",
                "actor_id": "human:dir_east",
                "rls_tags": {"region": "east"},
                "mode": "live",
                "emit_cards": True,
            },
        )
        assert s_east["ok"], s_east
        east_sid = s_east["data"]["session_id"]
        dash_empty = s_east["data"]["card"]["payload"]["dashboard"]
        assert dash_empty["onboarding"] is not None
        assert dash_empty["kpi_strip"] == []

        # 2. Seed East + West ledgers & cases
        s_west = srv.call_tool(
            "open_session",
            {
                "runtime_module": str(mod_file),
                "db_path": str(db_path),
                "role": "DirectorRole",
                "actor_id": "human:dir_west",
                "rls_tags": {"region": "west"},
                "mode": "live",
                "emit_cards": True,
            },
        )
        assert s_west["ok"], s_west
        west_sid = s_west["data"]["session_id"]

        assert srv.call_tool("invoke_action", {"session_id": east_sid, "action": "MetricsService.seed_ledger", "params": {"ledger_id": "L-E", "region": "east", "reserve_cash": "5000.00"}})["ok"]
        assert srv.call_tool("invoke_action", {"session_id": east_sid, "action": "MetricsService.create_case", "params": {"case_id": "C-E1", "region": "east", "amount": "622.00", "status": "done"}})["ok"]
        assert srv.call_tool("invoke_action", {"session_id": east_sid, "action": "MetricsService.create_case", "params": {"case_id": "C-E2", "region": "east", "amount": "400.00", "status": "open"}})["ok"]

        assert srv.call_tool("invoke_action", {"session_id": west_sid, "action": "MetricsService.seed_ledger", "params": {"ledger_id": "L-W", "region": "west", "reserve_cash": "9000.00"}})["ok"]
        assert srv.call_tool("invoke_action", {"session_id": west_sid, "action": "MetricsService.create_case", "params": {"case_id": "C-W1", "region": "west", "amount": "350.00", "status": "done"}})["ok"]

        # 3. East Director sees explicit declared KPIs (overriding ledger reserve_cash!), RLS-isolated to East, broken_kpi skipped!
        hb_east = srv.call_tool("get_role_handbook", {"session_id": east_sid})
        assert hb_east["ok"], hb_east
        p_east = hb_east["data"]["card"]["payload"]
        d_east = p_east["dashboard"]
        assert d_east["onboarding"] is None
        k_east = d_east["kpi_strip"]
        assert [k["label"] for k in k_east] == ["累计单据金额", "总单据数", "完结率"]
        assert [k["formatted_value"] for k in k_east] == ["¥1,022.00", "2 单", "50%"]
        assert k_east[0]["entity"] == "RegionCase" and k_east[0]["source"] == "declared"
        assert k_east[1]["entity"] == "RegionCase"
        assert k_east[2]["entity"] == ""

        # Deduplication: kpi=True ops MUST NOT appear in secondary_readonly or shortcuts.readonly_ops
        sec_ops = {ro["operation"] for ro in d_east["secondary_readonly"]}
        assert "manual_report" in sec_ops
        assert not (sec_ops & {"total_case_amount", "total_case_count", "completion_rate", "broken_kpi"})
        short_ro_ops = {ro["operation"] for ro in p_east["shortcuts"]["readonly_ops"]}
        assert "manual_report" in short_ro_ops
        assert not (short_ro_ops & {"total_case_amount", "total_case_count", "completion_rate", "broken_kpi"})

        # 4. West Director sees strictly isolated West KPIs!
        hb_west = srv.call_tool("get_role_handbook", {"session_id": west_sid})
        assert hb_west["ok"], hb_west
        k_west = hb_west["data"]["card"]["payload"]["dashboard"]["kpi_strip"]
        assert [k["formatted_value"] for k in k_west] == ["¥350.00", "1 单", "100%"]

        # 5. Unauthorized ViewerRole sees ZERO Director KPIs and cleanly falls back to automatic ledger KPIs!
        s_view = srv.call_tool(
            "open_session",
            {
                "runtime_module": str(mod_file),
                "db_path": str(db_path),
                "role": "ViewerRole",
                "actor_id": "human:viewer_east",
                "rls_tags": {"region": "east"},
                "mode": "live",
                "emit_cards": True,
            },
        )
        assert s_view["ok"], s_view
        k_view = s_view["data"]["card"]["payload"]["dashboard"]["kpi_strip"]
        assert any(k["label"] == "备用金余额" and k["formatted_value"] == "¥5,000.00" for k in k_view), k_view
        assert not any(k.get("source") == "declared" for k in k_view)
    finally:
        srv.session_manager.close_all()
