"""Permanent Double Meta-Ratchet regression tests for Correctness Loop v5.

Locks down every P0 / P1 / P2 defect uncovered across:
- Cluster 1: Public @webhook isolation, unknown rls_tags key guard, public portal rls_tags hygiene,
  actor_type='agent' propagation, tx.generate_id(str) TypeError, bind_role wildcard RLS guard,
  masked DB value redaction in InvariantError & ledger, SyncRule SAVEPOINT clean rollback,
  read-only inspect_sync_links / verify_differential_falsification(advance_clock_seconds),
  per-entity Gate_Public_Ref_Reachability_Advisory, master-entity reversible FSM liveness,
  call_readonly_service return_choice_labels, conflict-free flat field labels & outbox labels.
- Cluster 2: Mermaid FLOWCHART_INIT zero-overlap geometry config, cross-service Ref.where(status=...)
  & direct status assignment transitions, happy_path recovery pruning + Outbox->Webhook bridging,
  dispatch_* preservation, service_boundary @webhook distinction, zero raw English on BP_RECV.
"""

from __future__ import annotations

import hashlib
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import ClassVar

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
from openontology.mcp._identity_roster import build_identity_roster
from openontology.mcp._m0_worker_helpers import format_staged_outbox
from openontology.mcp.builder_tools import ScenarioStep, check_pim_gates
from openontology.mcp.fde_tools import inspect_sync_links, verify_differential_falsification
from openontology.mcp.m0_tools import M0SessionManager, OpenSessionParams
from openontology.runtime import (
    OntologyRuntime,
    OrganAdapter,
    RuntimeGateway,
    ServiceAdapter,
    SyncRule,
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_p0_public_surface_blocks_webhook_unknown_rls_and_preserves_agent_type(tmp_path: Path) -> None:
    """Locks down P0-1 (@webhook hidden & forbidden on surface='public'), P0-2 (UNKNOWN_RLS_TAG_KEY),
    public_portals empty rls_tags, and actor_type='agent' end-to-end propagation."""
    pkg = tmp_path / "r5_public_pkg"
    dom_dir = pkg / "domain"
    rt_dir = pkg / "runtime"
    dom_dir.mkdir(parents=True)
    rt_dir.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (rt_dir / "__init__.py").write_text("", encoding="utf-8")
    (dom_dir / "__init__.py").write_text(
        '''
from __future__ import annotations
from decimal import Decimal
from typing import ClassVar
from openontology import (
    Entity, InvariantError, Ontology, ReadContext, Ref, Role, Service, ServiceInterface,
    TxContext, Value, action, field, op, sop, webhook,
)

onto = Ontology("r5_lab", description="实验室运营测试")
mod_m = onto.module("master", label="基础档案")
mod_b = onto.module("booking", label="预约结算")

class PubInst(Value):
    inst_id: str = field(description="仪器编号")
    category: str = field(description="仪器类别")
    calibration_status: str = field(description="校准状态")

@mod_m.entity(kind="master")
class LabSite(Entity):
    """实验室分部"""
    site_id: str = field(primary_key=True, description="分部编号")
    name: str = field(description="分部名称")
    region_tag: str = field(rls_tag=True, description="所属区域")
    status: str = field(default="active", choices=("active", "inactive"), choice_labels={"active": "启用", "inactive": "停用"}, description="状态")
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {"active": ("inactive",), "inactive": ("active",)}

    @action(roles=("CoordRole", "admin"), description="停用分部")
    def deactivate(self) -> None:
        self.status = "inactive"

    @action(roles=("CoordRole", "admin"), description="启用分部")
    def activate(self) -> None:
        self.status = "active"

@mod_m.entity(kind="master")
class LabInst(Entity):
    """实验仪器"""
    inst_id: str = field(primary_key=True, description="仪器编号")
    name: str = field(description="仪器名称")
    category: str = field(choices=("cryo_em", "sequencer"), choice_labels={"cryo_em": "冷冻电镜", "sequencer": "测序仪"}, description="仪器类别")
    calibration_status: str = field(default="calibrated", choices=("calibrated", "expired"), choice_labels={"calibrated": "已校准", "expired": "已过期"}, description="校准状态")
    secret_cost: str = field(default="", masked=True, description="内部底价")
    region_tag: str = field(rls_tag=True, description="所属区域")

@mod_m.entity(kind="master")
class LabClient(Entity):
    """科研客户"""
    client_id: str = field(primary_key=True, description="客户编号")
    name: str = field(description="客户名称")
    region_tag: str = field(rls_tag=True, description="所属区域")

@mod_b.entity(kind="document")
class LabOrder(Entity):
    """预约单"""
    order_id: str = field(primary_key=True, auto_generate=True, id_prefix="ORD-", description="预约单号")
    client: Ref[LabClient] = field(description="科研客户")
    inst: Ref[LabInst] = field(description="预约仪器")
    amount: Decimal = field(default=Decimal("100.00"), description="金额")
    region_tag: str = field(rls_tag=True, description="所属区域")
    status: str = field(default="submitted", description="状态")
    __state_labels__: ClassVar[dict[str, str]] = {"submitted": "待受理", "completed": "已完工", "settled": "已结算"}
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {"submitted": ("completed",), "completed": ("settled",), "settled": ()}

    @action(roles=("CoordRole", "admin"), description="标记完工")
    def complete(self) -> None:
        self.status = "completed"

class PubCatalogApi(ServiceInterface):
    """公开目录契约"""
    @op(readonly=True, description="公开查询仪器")
    def list_insts(self, category: str = "") -> list[PubInst]: ...

@mod_b.service
class PubCatalogService(Service, PubCatalogApi):
    """公开目录服务"""
    @op(readonly=True, description="公开查询仪器")
    def list_insts(self, tx: ReadContext, category: str = "") -> list[PubInst]:
        rows = tx.query(LabInst)
        if category.strip():
            rows = [r for r in rows if r.category == category.strip()]
        return [PubInst(inst_id=r.inst_id, category=r.category, calibration_status=r.calibration_status) for r in rows]

class PayCbApi(ServiceInterface):
    """支付回调契约"""
    @webhook(idempotency_field="event_id", description="支付到账回调")
    def on_paid(self, event_id: str, order_id: str) -> str: ...

@mod_b.service
class PayCbService(Service, PayCbApi):
    """支付到账回调服务"""
    @webhook(idempotency_field="event_id", description="支付到账回调")
    def on_paid(self, tx: TxContext, event_id: str, order_id: str) -> str:
        o = tx.require(LabOrder, order_id)
        if o.status != "completed":
            raise InvariantError("未完工", code="NOT_COMPLETED")
        o.status = "settled"
        return o.order_id

@mod_b.service
class OrderService(Service):
    """预约服务"""
    @op(roles=("PortalRole", "CoordRole", "admin"), description="提交预约")
    def submit_order(self, tx: TxContext, client: Ref[LabClient], inst: Ref[LabInst]) -> str:
        c = tx.require(LabClient, client)
        i = tx.require(LabInst, inst)
        oid = tx.generate_id(LabOrder)
        tx.add(LabOrder(order_id=oid, client=c.client_id, inst=i.inst_id, region_tag=i.region_tag, status="submitted"))
        return oid

@mod_b.service
class PublicBookingPortalService(Service):
    """对外自助预约门户服务（public Service，入参纯字符串零内部实体引用泄露）"""
    public = True
    @op(roles=("PortalRole", "CoordRole", "admin"), description="自助提交仪器预约")
    def submit_public_order(self, tx: TxContext, client: str, inst: str) -> str:
        c = tx.require(LabClient, client)
        i = tx.require(LabInst, inst)
        oid = tx.generate_id(LabOrder)
        tx.add(LabOrder(order_id=oid, client=c.client_id, inst=i.inst_id, region_tag=i.region_tag, status="submitted"))
        return oid

@mod_b.role(public=True, label="客户预约窗口")
class PortalRole(Role):
    """外部客户预约窗口"""
    allowed_actions = (OrderService.submit_order,)
    @sop(trigger="客户提交预约")
    def handle(self) -> str:
        """办理预约"""

@mod_b.role(label="实验室排班岗")
class CoordRole(Role):
    """实验室排班岗"""
    allowed_actions = (OrderService.submit_order, LabOrder.complete, LabSite.deactivate, LabSite.activate)
    @sop(trigger="处理预约")
    def handle(self) -> str:
        """处理预约"""
''',
        encoding="utf-8",
    )
    (rt_dir / "app_runtime.py").write_text(
        '''
from __future__ import annotations
from pathlib import Path
from openontology import Actor
from openontology.runtime import OntologyRuntime, RuntimeGateway
from r5_public_pkg import domain as dom

def build_runtime(*, db_url: str | None = None, adapter_state_dir: str | Path | None = None) -> OntologyRuntime:
    rt = OntologyRuntime(dom.onto, db_url=db_url or "sqlite:///:memory:")
    rt.bind_human_role(dom.CoordRole)
    rt.bind_human_role(dom.PortalRole)
    rt.attach_gateway(RuntimeGateway(rt, resolve_actor=lambda _ctx: Actor(actor_id="ext:guest", role="PortalRole", unmasked=False)))
    return rt
''',
        encoding="utf-8",
    )

    import sys

    sys.path.insert(0, str(tmp_path))
    try:
        # 1. check_pim_gates: reversible master FSM passes (0 violations), and Gate_Public_Ref_Reachability_Advisory
        #    specifically catches Client (Ref[LabClient]) lacking public readonly lookup even though PubCatalogService exists!
        gate_res = check_pim_gates(str(dom_dir / "__init__.py"), check_subprocess_isolation=True)
        assert gate_res["passed"] is True, f"Master reversible FSM must not trigger deadlock violation: {gate_res}"
        pub_ref_warns = [w["detail"] for w in gate_res["warnings"] if w["gate"] == "Gate_Public_Ref_Reachability_Advisory"]
        assert any("LabClient" in d for d in pub_ref_warns), f"Expected per-entity warning for LabClient, got {pub_ref_warns}"
        assert not any("LabInst" in d for d in pub_ref_warns), f"LabInst IS publicly queryable, should not warn: {pub_ref_warns}"

        # 2. Seed DB with an AI digital employee and master/document records
        db_file = tmp_path / "r5.sqlite3"
        import r5_public_pkg.domain as r5_dom
        import r5_public_pkg.runtime.app_runtime as r5_rt_mod

        rt = r5_rt_mod.build_runtime(db_url=f"sqlite:///{db_file}")
        try:
            with rt._session_factory() as s:
                s.add(r5_dom.LabSite(site_id="S-SH", name="上海分部", region_tag="shanghai", status="active"))
                s.add(r5_dom.LabInst(inst_id="I-1", name="冷冻电镜", category="cryo_em", calibration_status="calibrated", secret_cost="SECRET-COST-999", region_tag="shanghai"))
                s.add(r5_dom.LabClient(client_id="C-1", name="张江研究院", region_tag="shanghai"))
                s.add(r5_dom.LabOrder(order_id="ORD-1", client="C-1", inst="I-1", region_tag="shanghai", status="completed"))
                s.commit()
            rt.actors.register(actor_id="agent:xiaoxing", display_name="小星·AI排班员", target_name="CoordRole", actor_type="agent", rls_tags={"region_tag": "shanghai"})
            rt.actors.register(actor_id="human:chen", display_name="陈敏", target_name="CoordRole", actor_type="human", rls_tags={"region_tag": "shanghai"})

            # Roster check: public_portals MUST NOT inherit viewer's rls_tags!
            roster = build_identity_roster(
                rt,
                ontology_label="实验室运营测试",
                mode="live",
                viewer_actor=Actor(actor_id="human:chen", role="CoordRole", rls_tags={"region_tag": "shanghai"}),
            )
            assert roster["public_portals"]
            for pp in roster["public_portals"]:
                assert pp["default_actor"]["rls_tags"] == {}, "Public portal must never inherit internal viewer rls_tags"

            # bind_role wildcard RLS guard
            with pytest.raises(PermissionDeniedError) as exc_wild:
                rt.bind_role(r5_dom.CoordRole, rls_tags={"region_tag": "*"})
            assert exc_wild.value.code == "WILDCARD_RLS_FORBIDDEN"
        finally:
            rt.close()

        # 3. M0SessionManager checks:
        mgr = M0SessionManager(allow_admin=False)
        try:
            # P0-2: Unknown rls_tags key 'site' hard-fails with UNKNOWN_RLS_TAG_KEY
            with pytest.raises(Exception) as exc_rls:
                mgr.open_session(
                    OpenSessionParams(
                        runtime_module=str(rt_dir / "app_runtime.py"),
                        role="CoordRole",
                        db_path=str(db_file),
                        rls_tags={"site": "上海张江分部"},
                    )
                )
            assert "UNKNOWN_RLS_TAG_KEY" in str(exc_rls.value) or getattr(exc_rls.value, "code", "") == "UNKNOWN_RLS_TAG_KEY"

            # P0-1: Public surface hides @webhook AND hard-blocks dry_run & invoke on PayCbService.on_paid
            pub_res = mgr.open_session(
                OpenSessionParams(
                    runtime_module=str(rt_dir / "app_runtime.py"),
                    surface="public",
                    role="PortalRole",
                    db_path=str(db_file),
                )
            )
            pub_sid = pub_res["session_id"]
            pub_write_names = [w["name"] for w in pub_res["card"]["payload"]["shortcuts"]["write_ops"]]
            assert "PayCbService.on_paid" not in pub_write_names, f"@webhook leaked into public write_ops: {pub_write_names}"
            assert "PublicBookingPortalService.submit_public_order" in pub_write_names
            # RFC-0012 Decision 1: private OrderService is NOT flattened onto surface='public' via PortalRole!
            assert "OrderService.submit_order" not in pub_write_names

            with pytest.raises(Exception) as exc_wh_dry:
                mgr.call(pub_sid, "dry_run_action", {"action": "PayCbService.on_paid", "params": {"event_id": "E1", "order_id": "ORD-1"}})
            assert "WEBHOOK_PUBLIC_SURFACE_FORBIDDEN" in str(exc_wh_dry.value) or getattr(exc_wh_dry.value, "code", "") == "WEBHOOK_PUBLIC_SURFACE_FORBIDDEN"

            with pytest.raises(Exception) as exc_wh_inv:
                mgr.call(pub_sid, "invoke_action", {"action": "PayCbService.on_paid", "params": {"event_id": "E1", "order_id": "ORD-1"}})
            assert "WEBHOOK_PUBLIC_SURFACE_FORBIDDEN" in str(exc_wh_inv.value) or getattr(exc_wh_inv.value, "code", "") == "WEBHOOK_PUBLIC_SURFACE_FORBIDDEN"

            # Readonly service on unscoped surface='public' MUST see real rows across RLS-tagged entities
            # AND return return_choice_labels (cryo_em -> 冷冻电镜, calibrated -> 已校准)
            ro_res = mgr.call(pub_sid, "call_readonly_service", {"service": "PubCatalogService", "operation": "list_insts", "params": {}})
            assert len(ro_res["result"]) == 1 and ro_res["result"][0]["inst_id"] == "I-1", f"Public catalog returned empty: {ro_res}"
            ret_choices = ro_res["card"]["payload"].get("return_choice_labels") or {}
            assert ret_choices.get("category", {}).get("cryo_em") == "冷冻电镜"
            assert ret_choices.get("calibration_status", {}).get("calibrated") == "已校准"

            # Public write action (PublicBookingPortalService.submit_public_order) on unscoped surface='public' MUST resolve
            # RLS-tagged Client & Inst cleanly and create a new order!
            pub_sub = mgr.call(pub_sid, "invoke_action", {"action": "PublicBookingPortalService.submit_public_order", "params": {"client": "C-1", "inst": "I-1"}})
            assert str(pub_sub["result"]["return_value"]).startswith("ORD-")

            # Public NOT_FOUND error must be localized in Chinese without telling anonymous guests "请先创建"
            with pytest.raises(Exception) as exc_pub_nf:
                mgr.call(pub_sid, "dry_run_action", {"action": "PublicBookingPortalService.submit_public_order", "params": {"client": "NO-SUCH", "inst": "I-1"}})
            assert "未找到编号为「NO-SUCH」的科研客户" in str(exc_pub_nf.value)
            assert "请先创建" not in str(exc_pub_nf.value)

            # Digital employee actor_type="agent" propagates to summary, CardActor, and list_sessions()
            ag_res = mgr.open_session(
                OpenSessionParams(
                    runtime_module=str(rt_dir / "app_runtime.py"),
                    role="CoordRole",
                    actor_id="agent:xiaoxing",
                    db_path=str(db_file),
                )
            )
            assert ag_res["actor"]["actor_type"] == "agent"
            assert ag_res["card"]["actor"]["actor_type"] == "agent"
            listed = [s for s in mgr.list_sessions() if s["actor_id"] == "agent:xiaoxing"]
            assert listed and listed[0]["actor_type"] == "agent"
        finally:
            mgr.close_all()
    finally:
        sys.path.remove(str(tmp_path))


def test_p1_engine_savepoint_rollback_masked_error_redaction_and_tx_generate_id_typecheck(tmp_path: Path) -> None:
    """Locks down: (1) tx.generate_id('str') explicit TypeError; (2) InvariantError + ledger redact persisted
    masked DB values while preserving InvariantError class/code; (3) SyncRule build_payload exception cleanly rolls
    back without SQLite 'no such savepoint' crash; (4) inspect_sync_links & verify_differential_falsification keep
    live DB SHA-256 unchanged and honor advance_clock_seconds."""
    onto = Ontology("r5_engine_test", description="引擎加固验证")

    @onto.entity(kind="document")
    class Ticket(Entity):
        """工单"""
        ticket_id: str = field(primary_key=True, auto_generate=True, id_prefix="TK-", description="工单编号")
        secret_phone: str = field(default="", masked=True, description="联系电话")
        status: str = field(default="open", description="状态")
        __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {"open": ("done",), "done": ()}

        @action(roles=("OpRole", "admin"), description="完工")
        def finish(self) -> None:
            self.status = "done"

        @action(roles=("OpRole", "admin"), description="触发包含脱敏值的校验异常")
        def fail_with_secret(self) -> None:
            raise InvariantError(f"手机号 {self.secret_phone} 格式异常", code="BAD_PHONE")

    @onto.action(roles=("OpRole", "admin"), description="错误传字符串给 generate_id")
    def bad_gen_id(tx: TxContext) -> str:
        return tx.generate_id("Ticket")  # type: ignore[arg-type]

    @onto.role
    class OpRole(Role):
        """操作员"""
        allowed_actions = (Ticket.finish, Ticket.fail_with_secret, bad_gen_id)
        @sop(trigger="工单处理")
        def run(self) -> str:
            """处理"""

    db_file = tmp_path / "eng.sqlite3"
    rt = OntologyRuntime(onto, db_url=f"sqlite:///{db_file}")
    try:
        rt.bind_human_role(OpRole)
        with rt._session_factory() as s:
            s.add(Ticket(ticket_id="TK-1", secret_phone="13899998888", status="open"))
            s.commit()

        sdk = rt.osdk(Actor(actor_id="human:op1", role="OpRole", unmasked=False))

        # 1. tx.generate_id("str") raises explicit TypeError
        with pytest.raises(TypeError, match="必须传入 Entity 实体类"):
            sdk.actions.invoke("bad_gen_id")

        # 2. InvariantError preserves exact subclass & code while redacting stored masked phone value in both error & ledger
        with pytest.raises(InvariantError) as exc_inv:
            sdk.actions.invoke("Ticket.fail_with_secret", ticket_id="TK-1")
        assert exc_inv.value.code == "BAD_PHONE"
        assert "13899998888" not in str(exc_inv.value)
        assert "***" in str(exc_inv.value)
        led = rt.ledger(limit=5)
        assert led and "13899998888" not in str(led[0].get("error_message") or "")

        # 3. SyncRule build_payload exception cleanly rolls back transaction without SQLite savepoint crash
        rt.bind_sync_channel("erp", ServiceAdapter({"push": lambda **kw: {"ok": True}}))
        rt.bind_sync_rule(
            SyncRule(
                rule_id="broken_rule",
                entity=Ticket,
                on_transition=(("open",), ("done",)),
                target="erp",
                operation="push",
                build_payload=lambda ctx: (_ for _ in ()).throw(RuntimeError("boom_in_sync_rule")),
            )
        )
        with pytest.raises(GovernanceViolationError) as exc_sync:
            sdk.actions.invoke("Ticket.finish", ticket_id="TK-1")
        assert exc_sync.value.code == "SYNC_RULE_EVAL_ERROR"
        # Ticket status must remain 'open' (rolled back cleanly, no 'no such savepoint' OperationalError!)
        assert sdk.objects(Ticket).get("TK-1").status == "open"
    finally:
        rt.close()

    # 4. inspect_sync_links(db_path=...) MUST NOT mutate live DB SHA-256
    rt_mod_file = tmp_path / "r5_eng_rt.py"
    rt_mod_file.write_text(
        '''
from __future__ import annotations
from datetime import timedelta
from typing import ClassVar
from openontology import Entity, Ontology, Role, TxContext, action, field, sop
from openontology.runtime import OntologyRuntime

onto = Ontology("r5_clock_test", description="时钟与只读探针测试")

@onto.entity(kind="document")
class Job(Entity):
    """作业单"""
    job_id: str = field(primary_key=True, description="编号")
    escalated: bool = field(default=False, description="已超时")
    status: str = field(default="open", description="状态")
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {"open": ("closed",), "closed": ()}

    @action(roles=("WorkerRole", "admin"), description="关单")
    def close(self) -> None:
        self.status = "closed"

@onto.action(roles=("ClockDaemon",), schedule_every=timedelta(hours=1), description="超时巡检")
def scan_timeout(tx: TxContext) -> int:
    n = 0
    for j in tx.query(Job, status="open"):
        if not j.escalated:
            j.escalated = True
            n += 1
    return n

@onto.role
class WorkerRole(Role):
    """作业员"""
    allowed_actions = (Job.close,)
    @sop(trigger="作业")
    def work(self) -> str:
        """作业"""

def build_runtime(*, db_url: str | None = None, adapter_state_dir=None) -> OntologyRuntime:
    rt = OntologyRuntime(onto, db_url=db_url or "sqlite:///:memory:")
    rt.bind_human_role(WorkerRole)
    return rt
''',
        encoding="utf-8",
    )
    clk_db = tmp_path / "clk.sqlite3"
    import importlib.util

    spec = importlib.util.spec_from_file_location("r5_eng_rt_mod", rt_mod_file)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    rt2 = mod.build_runtime(db_url=f"sqlite:///{clk_db}")
    try:
        with rt2._session_factory() as s:
            s.add(mod.Job(job_id="J-1", status="open"))
            s.commit()
    finally:
        rt2.close()

    before_hash = _sha256(clk_db)
    links_res = inspect_sync_links(str(rt_mod_file), db_path=str(clk_db))
    assert links_res["count"] == 0
    assert _sha256(clk_db) == before_hash, "inspect_sync_links must NEVER mutate live brain.sqlite3 SHA-256!"

    # verify_differential_falsification honors ScenarioStep.advance_clock_seconds AND preserves live DB SHA-256
    fals_res = verify_differential_falsification(
        str(rt_mod_file),
        db_path=str(clk_db),
        steps=[
            ScenarioStep(
                actor_id="human:w1",
                role="WorkerRole",
                action="Job.close",
                params={"job_id": "J-1"},
                advance_clock_seconds=7200,
            )
        ],
        require_probe=False,
    )
    assert fals_res["verdict"] == "CORROBORATED"
    assert _sha256(clk_db) == before_hash, "verify_differential_falsification must NEVER mutate live brain.sqlite3!"


def test_p1_mermaid_cross_service_webhook_happy_path_and_outbox_label_cleanup() -> None:
    """Locks down Mermaid Cluster 2 fixes: FLOWCHART_INIT margin+nodeSpacing, @webhook service_boundary tag,
    happy_path recovery-from-rejected pruning + Outbox->Webhook bridging + dispatch_* preservation,
    value_stream_overview Finance role inclusion, zero raw English on BP_RECV, and clean outbox labels."""
    onto = Ontology("r5_mm_demo", description="生物实验预约结算")
    mod_ops = onto.module("ops", label="预约运行")
    mod_fin = onto.module("fin", label="资金结算")

    @onto.agent_interface
    class BioAgency(AgentInterface):
        """第三方生物安全机构"""
        trust = "organ"
        @skill
        def review_biosafety_clearance(self) -> str: ...

    class PayGateway(ServiceInterface):
        """外部支付清算通道"""
        @op(description="发起外部收款清算")
        def request_pay(self, order_id: str, client_id: str) -> dict[str, str]: ...

    onto.use(PayGateway)

    @mod_ops.entity(kind="master")
    class Org(Entity):
        """科研客户单位"""
        org_id: str = field(primary_key=True, description="客户编号")

    @mod_ops.entity(kind="document")
    class Booking(Entity):
        """实验预约单"""
        booking_id: str = field(primary_key=True, description="预约单号（已核准状态有效）")
        client: Ref[Org] = field(description="科研客户单位")
        status: str = field(default="submitted", description="状态")
        __state_labels__: ClassVar[dict[str, str]] = {
            "submitted": "待受理",
            "approved": "已核准",
            "completed": "已完工",
            "settled": "已结算",
            "rejected": "已驳回",
        }
        __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
            "submitted": ("approved", "rejected"),
            "approved": ("completed",),
            "completed": ("settled",),
            "settled": (),
            "rejected": ("submitted",),
        }

        @action(roles=("Coord",), description="核准预约")
        def approve(self) -> None:
            if self.status != "submitted":
                raise InvariantError("x")
            self.status = "approved"

        @action(roles=("Coord",), description="重提已驳回预约")
        def resubmit(self) -> None:
            if self.status != "rejected":
                raise InvariantError("x")
            self.status = "submitted"

        @action(roles=("Coord",), description="派发生物安全复核")
        def dispatch_safety(self, tx: TxContext) -> None:
            if self.status not in ("submitted", "approved"):
                raise InvariantError("x")
            tx.add(WorkItem(item_id="W1", from_role="Coord", to_target="BioAgency", operation="review_biosafety_clearance", summary="复核"))

        @action(roles=("Oper",), description="实验完工")
        def complete(self) -> None:
            if self.status != "approved":
                raise InvariantError("x")
            self.status = "completed"

    @mod_ops.service
    class BookSvc(Service):
        """预约服务"""
        @op(roles=("Coord",), description="提交预约")
        def create_booking(self, tx: TxContext, client: Ref[Org]) -> str:
            tx.add(Booking(booking_id="B1", client=client, status="submitted"))
            return "B1"

    class PayCb(ServiceInterface):
        """回调契约"""
        @webhook(idempotency_field="event_id", description="到账回调")
        def on_paid(self, event_id: str, booking_id: str) -> str: ...

    @mod_fin.service
    class PayCbSvc(Service, PayCb):
        """支付到账回调服务"""
        @webhook(idempotency_field="event_id", description="到账回调")
        def on_paid(self, tx: TxContext, event_id: str, booking_id: str) -> str:
            b = tx.require(Booking, booking_id)
            if b.status != "completed":
                raise InvariantError("x")
            b.status = "settled"
            return b.booking_id

    @mod_fin.service
    class FinSvc(Service):
        """财务清算服务"""
        @op(roles=("Fin",), description="发起外部收款清算")
        def initiate_pay(self, tx: TxContext, booking_id: Ref.where(Booking, status="completed")) -> str:
            b = tx.require(Booking, booking_id)
            if b.status != "completed":
                raise InvariantError("x")
            tx.emit_service_call(PayGateway, "request_pay", params={"order_id": b.booking_id, "client_id": b.client})
            return b.booking_id

    @mod_ops.role
    class Coord(Role):
        """排班协调岗"""
        allowed_actions = (BookSvc.create_booking, Booking.approve, Booking.resubmit, Booking.dispatch_safety)
        @sop(trigger="协调")
        def h(self) -> str:
            """协调"""

    @mod_ops.role
    class Oper(Role):
        """实验操作岗"""
        allowed_actions = (Booking.complete,)
        @sop(trigger="实验")
        def h(self) -> str:
            """实验"""

    @mod_fin.role
    class Fin(Role):
        """财务结算岗"""
        allowed_actions = (FinSvc.initiate_pay,)
        @sop(trigger="结算")
        def h(self) -> str:
            """结算"""

    onto.flow("main_flow", title="预约到结算主流程", entities=(Booking,), roles=(Coord, Oper, Fin))

    mm = onto.to_mermaid()
    # 1. FLOWCHART_INIT has safe margin + wide nodeSpacing
    assert "'nodeSpacing': 84" in mm["service_boundary"]
    # 2. service_boundary distinguishes @webhook as 系统回调
    assert "（系统回调）" in mm["service_boundary"]
    # 3. happy_path prunes resubmit (rejected -> submitted), chains complete -> initiate_pay ==> PayGateway -.-> on_paid
    hp = mm["happy_path"]["mermaid"]
    assert "Booking_resubmit" not in hp
    assert "HP_OP_Booking_complete --> HP_OP_FinSvc_initiate_pay" in hp
    assert "HP_OP_FinSvc_initiate_pay ==>|异步外发| HP_RECV_PayGateway" in hp
    assert "HP_RECV_PayGateway -.->|回调结算| HP_OP_PayCbSvc_on_paid" in hp
    # 4. value_stream_overview includes Finance role
    assert "VS_Fin_Booking" in mm["value_stream_overview"]
    # 5. process_flows does NOT link create_booking -> initiate_pay or FL_START -> dispatch_safety
    pf = mm["process_flows"]["main_flow"]["mermaid"]
    assert "FL_OP_BookSvc_create_booking --> FL_OP_FinSvc_initiate_pay" not in pf
    assert "FL_START --> FL_OP_Booking_dispatch_safety" not in pf
    assert "FL_OP_Booking_complete --> FL_OP_FinSvc_initiate_pay" in pf
    assert "FL_RECV_PayGateway -.->|回调结算| FL_OP_PayCbSvc_on_paid" in pf
    # 6. business_process does NOT dump raw English review_biosafety in BP_RECV visible label and does NOT wire EXT_USER to @webhook
    bp = mm["business_process"]
    recv_line = bp.split("BP_RECV_BioAgency")[1].splitlines()[0]
    assert "review_biosafety" not in recv_line.split('["', 1)[1]
    assert "EXT_USER --> BP_OP_PayCbSvc_on_paid" not in bp
    # 7. format_staged_outbox trims parenthetical notes & maps client_id -> 科研客户单位编号
    ob = format_staged_outbox(
        onto,
        [{"target": "PayGateway", "operation": "request_pay", "params": {"booking_id": "B1", "client_id": "O1"}}],
        {"booking_id": "预约单号（已核准状态有效）"},
        lambda d, f: d or f,
    )
    assert ob[0]["param_labels"]["booking_id"] == "预约单号"
    assert ob[0]["param_labels"]["client_id"] == "科研客户单位编号"


def test_p1_cross_identity_right_to_left_authoritative_focus_and_tenant_guard(tmp_path: Path) -> None:
    """Locks down DSH P1-1: after user manually switches identity in the right workbench (ui_initiated=True)
    from actor A to actor B and opens a card, calling get_workbench_focus() with or without stale session A
    (since_seq=0, current_card_id='') returns actor B's authoritative focus instead of stale agent session A,
    while UI incremental polling (since_seq > 0) stays tab-isolated and cross-tenant switches NEVER leak."""
    from openontology.mcp.m0_tools import create_m0_mcp_server

    pkg = tmp_path / "r5_focus_pkg"
    (pkg / "domain").mkdir(parents=True)
    (pkg / "runtime").mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "runtime" / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "domain" / "__init__.py").write_text(
        '''
from __future__ import annotations
from typing import ClassVar
from openontology import Entity, Ontology, Role, field, sop

onto = Ontology("r5_focus_lab", description="跨身份焦点验证")

@onto.entity(kind="document")
class Booking(Entity):
    """预约单"""
    booking_id: str = field(primary_key=True, description="预约单号")
    region_tag: str = field(rls_tag=True, description="所属区域")
    status: str = field(default="submitted", description="状态")
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {"submitted": ()}

@onto.role(label="排班协调岗")
class CoordRole(Role):
    """排班协调岗"""
    allowed_actions = ()
    @sop(trigger="排班")
    def run(self) -> str:
        """排班"""

@onto.role(label="财务结算岗")
class FinRole(Role):
    """财务结算岗"""
    allowed_actions = ()
    @sop(trigger="结算")
    def run(self) -> str:
        """结算"""
''',
        encoding="utf-8",
    )
    (pkg / "runtime" / "focus_rt.py").write_text(
        '''
from __future__ import annotations
from openontology.runtime import OntologyRuntime
from r5_focus_pkg import domain as dom

def build_runtime(*, db_url: str | None = None, adapter_state_dir=None) -> OntologyRuntime:
    rt = OntologyRuntime(dom.onto, db_url=db_url or "sqlite:///:memory:")
    rt.bind_human_role(dom.CoordRole)
    rt.bind_human_role(dom.FinRole)
    return rt
''',
        encoding="utf-8",
    )

    import sys

    sys.path.insert(0, str(tmp_path))
    try:
        import r5_focus_pkg.domain as f_dom
        import r5_focus_pkg.runtime.focus_rt as f_rt

        db_file = tmp_path / "focus.sqlite3"
        rt = f_rt.build_runtime(db_url=f"sqlite:///{db_file}")
        try:
            with rt._session_factory() as s:
                s.add(f_dom.Booking(booking_id="BK-SH-01", region_tag="shanghai", status="submitted"))
                s.add(f_dom.Booking(booking_id="BK-SH-02", region_tag="shanghai", status="submitted"))
                s.add(f_dom.Booking(booking_id="BK-SZ-01", region_tag="suzhou", status="submitted"))
                s.commit()
            rt.actors.register(actor_id="human:chen", display_name="陈明", target_name="CoordRole", rls_tags={"region_tag": "shanghai"})
            rt.actors.register(actor_id="human:xu", display_name="许会计", target_name="FinRole", rls_tags={"region_tag": "shanghai"})
            rt.actors.register(actor_id="human:wu_sz", display_name="吴苏", target_name="FinRole", rls_tags={"region_tag": "suzhou"})
        finally:
            rt.close()

        srv = create_m0_mcp_server(allow_admin=False, session_store_path=tmp_path / "focus_store.json")
        try:
            rt_path = str(pkg / "runtime" / "focus_rt.py")
            # Turn 1: Left-side agent opens Chen Ming (shanghai) and queries BK-SH-01
            r1 = srv.call_tool("open_session", {"runtime_module": rt_path, "role": "CoordRole", "actor_id": "human:chen", "db_path": str(db_file)})
            assert r1["ok"] is True
            chen_sid = r1["data"]["session_id"]
            q1 = srv.call_tool("query_objects", {"session_id": chen_sid, "entity": "Booking", "where": {"booking_id": "BK-SH-01"}})
            assert q1["ok"] is True
            chen_seq = q1["data"]["focus_seq"]
            chen_card_id = q1["data"]["card"]["card_id"]

            # User clicks right workbench to switch to Xu Accountant (same Shanghai tenant) and opens BK-SH-02
            r2 = srv.call_tool(
                "open_session",
                {"runtime_module": rt_path, "role": "FinRole", "actor_id": "human:xu", "db_path": str(db_file), "ui_initiated": True},
            )
            assert r2["ok"] is True
            xu_sid = r2["data"]["session_id"]
            q2 = srv.call_tool(
                "query_objects",
                {"session_id": xu_sid, "entity": "Booking", "where": {"booking_id": "BK-SH-02"}, "ui_initiated": True},
            )
            assert q2["ok"] is True
            xu_card_id = q2["data"]["card"]["card_id"]

            # 1) Agent calls get_workbench_focus() with NO session_id -> MUST return Xu's BK-SH-02, NOT stale Chen!
            f_no_sid = srv.call_tool("get_workbench_focus", {})
            assert f_no_sid["ok"] is True
            assert f_no_sid["data"]["active_session_id"] == xu_sid
            assert f_no_sid["data"]["card"]["card_id"] == xu_card_id

            # 2) Agent mistakenly passes stale Chen session_id (since_seq=0, current_card_id='') ->
            #    MUST surface Xu's authoritative focus with switched_from_session_id & Chinese notice!
            f_stale = srv.call_tool("get_workbench_focus", {"session_id": chen_sid})
            assert f_stale["ok"] is True
            assert f_stale["data"]["active_session_id"] == xu_sid
            assert f_stale["data"]["card"]["card_id"] == xu_card_id
            assert f_stale["data"]["switched_from_session_id"] == chen_sid
            assert "许会计" in f_stale["data"]["notice"]

            # 3) Meanwhile, an independent UI tab still viewing Chen Ming polls with since_seq=chen_seq ->
            #    MUST remain unchanged (Xu's UI click MUST NOT hijack Chen's browser tab!)
            ui_poll = srv.call_tool(
                "get_workbench_focus",
                {"session_id": chen_sid, "since_seq": chen_seq, "current_card_id": chen_card_id},
            )
            assert ui_poll["ok"] is True
            assert ui_poll["data"]["unchanged"] is True
            assert ui_poll["data"]["active_session_id"] == chen_sid

            # 4) Security: If a Suzhou tenant user opens BK-SZ-01 in UI, Shanghai Chen's stale get_workbench_focus(session_id=chen_sid)
            #    MUST NEVER leak Suzhou's session or card!
            r_sz = srv.call_tool(
                "open_session",
                {"runtime_module": rt_path, "role": "FinRole", "actor_id": "human:wu_sz", "db_path": str(db_file), "ui_initiated": True},
            )
            assert r_sz["ok"] is True
            sz_sid = r_sz["data"]["session_id"]
            assert srv.call_tool(
                "query_objects",
                {"session_id": sz_sid, "entity": "Booking", "where": {"booking_id": "BK-SZ-01"}, "ui_initiated": True},
            )["ok"] is True

            f_cross_tenant = srv.call_tool("get_workbench_focus", {"session_id": chen_sid})
            assert f_cross_tenant["ok"] is True
            assert f_cross_tenant["data"]["active_session_id"] == chen_sid
            assert f_cross_tenant["data"]["card"]["card_id"] == chen_card_id
            assert "switched_from_session_id" not in f_cross_tenant["data"]
        finally:
            srv.session_manager.close_all()  # type: ignore[attr-defined]
    finally:
        sys.path.remove(str(tmp_path))


def test_p0_webhook_internal_role_isolation_falsifier_and_sync_rule_update_rls(tmp_path: Path) -> None:
    """Locks down Meta-Auditor R2 VETO fixes:
    1) P0: Non-admin internal roles (e.g. LabOperatorRole/CoordRole) NEVER see @webhook in sdk.tools(),
       open_session, get_role_handbook, or public_services, and get PermissionDeniedError(WEBHOOK_DIRECT_INVOKE_FORBIDDEN)
       on BOTH sdk.actions.invoke() AND M0 surface='role' dry_run/invoke — while RuntimeGateway.deliver_webhook()
       continues to work atomically and records ontology_webhook_receipts idempotently;
    2) DifferentialFalsifier red-team automatically probes unauthorized internal roles against @webhook (0 escapes, 0 dirty writes);
    3) P1: Admin/system UPDATE modifying only status (not rls_tag) triggers SyncRule while preserving exact entity
       rls_tags_json in BOTH ontology_outbox AND ontology_sync_links (never degenerating to '{}')."""
    import json
    import sqlite3
    import sys

    from openontology.runtime.falsifier import DifferentialFalsifier

    pkg = tmp_path / "r5_wh_rls_pkg"
    (pkg / "domain").mkdir(parents=True)
    (pkg / "runtime").mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "runtime" / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "domain" / "__init__.py").write_text(
        '''
from __future__ import annotations
from typing import ClassVar
from openontology import (
    Entity, InvariantError, Ontology, Role, Service, ServiceInterface,
    TxContext, action, field, op, sop, webhook,
)

onto = Ontology("r5_wh_rls", description="回调鉴权与同步租户测试")

@onto.entity(kind="document")
class LabOrder(Entity):
    """预约单"""
    order_id: str = field(primary_key=True, description="预约单号")
    region_tag: str = field(rls_tag=True, description="所属区域")
    status: str = field(default="submitted", description="状态")
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "submitted": ("approved",),
        "approved": ("completed",),
        "completed": ("settled",),
        "settled": (),
    }

    @action(roles=("CoordRole", "admin"), description="核准")
    def approve(self) -> None:
        if self.status != "submitted":
            raise InvariantError("状态不符", code="BAD_ST")
        self.status = "approved"

    @action(roles=("OpRole", "admin"), description="完工")
    def complete(self) -> None:
        if self.status != "approved":
            raise InvariantError("状态不符", code="BAD_ST")
        self.status = "completed"

class PayHookApi(ServiceInterface):
    """支付回调契约"""
    @webhook(idempotency_field="event_id", description="支付到账回调")
    def on_paid(self, event_id: str, order_id: str) -> str: ...

@onto.service
class PayHookService(Service, PayHookApi):
    """支付到账回调服务"""
    @webhook(idempotency_field="event_id", description="支付到账回调")
    def on_paid(self, tx: TxContext, event_id: str, order_id: str) -> str:
        o = tx.require(LabOrder, order_id)
        if o.status != "completed":
            raise InvariantError("未完工", code="NOT_COMPLETED")
        o.status = "settled"
        return f"SETTLED-{o.order_id}"

class PubPingApi(ServiceInterface):
    """公开查询"""
    @op(readonly=True, description="查询状态")
    def ping(self) -> str: ...

@onto.service
class PubPingService(Service, PubPingApi):
    """公开查询服务"""
    @op(readonly=True, description="查询状态")
    def ping(self, tx) -> str:
        return "ok"

@onto.role(label="排班协调岗")
class CoordRole(Role):
    """排班协调岗"""
    allowed_actions = (LabOrder.approve,)
    @sop(trigger="排班")
    def run(self) -> str:
        """排班"""

@onto.role(label="机台操作岗")
class OpRole(Role):
    """机台操作岗"""
    allowed_actions = (LabOrder.complete,)
    @sop(trigger="操作")
    def run(self) -> str:
        """操作"""
''',
        encoding="utf-8",
    )
    (pkg / "runtime" / "wh_rls_rt.py").write_text(
        '''
from __future__ import annotations
from openontology import Actor
from openontology.runtime import OntologyRuntime, RuntimeGateway, ServiceAdapter, SyncRule
from r5_wh_rls_pkg import domain as dom

def build_runtime(*, db_url: str | None = None, adapter_state_dir=None) -> OntologyRuntime:
    rt = OntologyRuntime(dom.onto, db_url=db_url or "sqlite:///:memory:")
    rt.bind_human_role(dom.CoordRole)
    rt.bind_human_role(dom.OpRole)
    rt.bind_sync_channel("lims", ServiceAdapter({"push": lambda **kw: {"external_id": f"EXT-{kw['order_id']}"}}))
    rt.bind_sync_rule(
        SyncRule(
            rule_id="push_on_approve",
            entity=dom.LabOrder,
            on_transition=(("submitted",), ("approved",)),
            target="lims",
            operation="push",
            build_payload=lambda ctx: {"order_id": ctx.entity_id},
            dead_letter_role="CoordRole",
        )
    )
    rt.attach_gateway(RuntimeGateway(rt, resolve_actor=lambda _ctx: Actor(actor_id="ext:gw", role="__public__", unmasked=False)))
    return rt
''',
        encoding="utf-8",
    )

    sys.path.insert(0, str(tmp_path))
    try:
        import r5_wh_rls_pkg.domain as w_dom
        import r5_wh_rls_pkg.runtime.wh_rls_rt as w_rt

        db_file = tmp_path / "wh_rls.sqlite3"
        rt = w_rt.build_runtime(db_url=f"sqlite:///{db_file}")
        try:
            with rt._session_factory() as s:
                s.add(w_dom.LabOrder(order_id="ORD-SH-1", region_tag="shanghai", status="submitted"))
                s.add(w_dom.LabOrder(order_id="ORD-SH-2", region_tag="shanghai", status="completed"))
                s.commit()
            rt.actors.register(actor_id="human:op", display_name="周工", target_name="OpRole", rls_tags={"region_tag": "shanghai"})
            rt.actors.register(actor_id="human:coord", display_name="陈明", target_name="CoordRole", rls_tags={"region_tag": "shanghai"})

            # 1) P0: Non-admin OpRole MUST NOT see PayHookService.on_paid in sdk.tools() and MUST be blocked on invoke()
            op_actor = Actor(actor_id="human:op", role="OpRole", rls_tags={"region_tag": "shanghai"})
            op_sdk = rt.osdk(op_actor)
            tool_names = {t["name"] for t in op_sdk.tools()}
            assert "PayHookService.on_paid" not in tool_names, f"@webhook leaked into OpRole sdk.tools(): {tool_names}"
            with pytest.raises(PermissionDeniedError) as exc_wh:
                op_sdk.actions.invoke("PayHookService.on_paid", event_id="FORGED-1", order_id="ORD-SH-2")
            assert exc_wh.value.code == "WEBHOOK_DIRECT_INVOKE_FORBIDDEN"
            assert op_sdk.objects(w_dom.LabOrder).get("ORD-SH-2").status == "completed"

            # 2) Legitimate RuntimeGateway.deliver_webhook() succeeds & records ontology_webhook_receipts idempotently!
            assert rt.gateway is not None
            wh1 = rt.gateway.deliver_webhook("PayHookService", "on_paid", event_id="EVT-REAL-1", order_id="ORD-SH-2")
            assert wh1.status == "OK" and wh1.result == "SETTLED-ORD-SH-2"
            wh2 = rt.gateway.deliver_webhook("PayHookService", "on_paid", event_id="EVT-REAL-1", order_id="ORD-SH-2")
            assert wh2.status == "OK" and wh2.run_id == wh1.run_id  # idempotent cache hit!

            # 3) P1: Admin (rls_tags={}) UPDATE modifying ONLY status triggers SyncRule -> MUST preserve entity region_tag!
            admin_sdk = rt.osdk(Actor(actor_id="seed:admin", role="admin", unmasked=True))
            admin_sdk.actions.invoke("LabOrder.approve", order_id="ORD-SH-1")

            # 4) DifferentialFalsifier red-team MUST probe PayHookService.on_paid with internal role & pass CORROBORATED!
            fals_rep = DifferentialFalsifier().evaluate(rt, run_bfs_exploration=False, run_adversarial=True)
            assert fals_rep.verdict == "CORROBORATED", f"Falsifier counterexamples: {fals_rep.counterexamples}"
            assert fals_rep.adversarial_escapes == 0
            assert fals_rep.dirty_external_writes == 0
            assert fals_rep.adversarial_cases_executed >= 3  # approve + complete + PayHookService.on_paid
        finally:
            rt.close()

        # Verify persisted SQLite outbox, sync_links, and webhook_receipts directly
        conn = sqlite3.connect(str(db_file))
        try:
            ob_rows = conn.execute("SELECT target, operation, rls_tags_json FROM ontology_outbox WHERE origin='psm_sync'").fetchall()
            assert ob_rows and json.loads(ob_rows[0][2]) == {"region_tag": "shanghai"}, f"Outbox lost entity RLS: {ob_rows}"
            sl_rows = conn.execute("SELECT entity_id, external_id, rls_tags_json FROM ontology_sync_links").fetchall()
            assert sl_rows and json.loads(sl_rows[0][2]) == {"region_tag": "shanghai"}, f"SyncLink lost entity RLS: {sl_rows}"
            wh_rows = conn.execute("SELECT webhook_key FROM ontology_webhook_receipts").fetchall()
            assert len(wh_rows) == 1 and "EVT-REAL-1" in wh_rows[0][0]
        finally:
            conn.close()

        # 5) M0 surface='role' & surface='public' checks: webhook hidden & hard-blocked in both!
        mgr = M0SessionManager(allow_admin=False)
        try:
            rt_path = str(pkg / "runtime" / "wh_rls_rt.py")
            role_res = mgr.open_session(OpenSessionParams(runtime_module=rt_path, role="OpRole", actor_id="human:op", db_path=str(db_file)))
            assert "PayHookService.on_paid" not in role_res["role_summary"]["allowed_actions"]
            hb = mgr.call(role_res["session_id"], "get_role_handbook", {})
            assert not any(t["name"] == "PayHookService.on_paid" for t in hb.get("tools", []))
            with pytest.raises(PermissionDeniedError) as exc_m0_dr:
                mgr.call(role_res["session_id"], "dry_run_action", {"action": "PayHookService.on_paid", "params": {"event_id": "X", "order_id": "ORD-SH-1"}})
            assert exc_m0_dr.value.code == "WEBHOOK_DIRECT_INVOKE_FORBIDDEN"
            with pytest.raises(PermissionDeniedError) as exc_m0_inv:
                mgr.call(role_res["session_id"], "invoke_action", {"action": "PayHookService.on_paid", "params": {"event_id": "X", "order_id": "ORD-SH-1"}})
            assert exc_m0_inv.value.code == "WEBHOOK_DIRECT_INVOKE_FORBIDDEN"

            pub_res = mgr.open_session(OpenSessionParams(runtime_module=rt_path, surface="public", db_path=str(db_file)))
            assert "PayHookService" not in pub_res["role_summary"]["public_services"]
            assert "PubPingService" in pub_res["role_summary"]["public_services"]
        finally:
            mgr.close_all()
    finally:
        sys.path.remove(str(tmp_path))
