"""Permanent Round v3 M2 Double-Ratchet Regression Suite.

Locks in every P0, P1, and scoped P2 fix from Round v3:
1. identity_directory surface isolation (public/mailbox blocked), multi-tenant RLS isolation,
   host path stripping, and non-zero tenant-scoped WorkItem pending counts.
2. production mode backend hard lock without explicit locked_actor, locked_actor mode/surface lock,
   strict sandbox_peer_session_id validation, LRU eviction shared sandbox survival + intercept persistence,
   and rls_tags-aware session deduplication.
3. verify_differential_falsification zero-pollution on persistent db_path (SHA-256 unchanged),
   DifferentialFalsifier masked field redaction, Track 2 RBAC accuracy, full-precision _norm_compare,
   and unknown snapshot key / missing __aggregates__ detection.
4. Full-chain stored-entity masked value redaction in ServiceOutbox errors/DLQ, invoke_external sync returns,
   and sdk.call_readonly returns (including renamed echo keys).
5. Optional[Ref.where(...)] top-level schema hoisting + Gate 7 string Ref.where detection + inspect_ontology ref_where,
   non-prefix floor price blocking in select_ref_option_price, FSM_Edge_Reachability private self._* helpers,
   BrainSimulator seeded Outbox drain, workbench_harness XSS/CSRF/Origin guard, Mailbox per-entity payload labels,
   choice_labels in Ref dropdowns, and Outbox/retire danger styling.
"""

from __future__ import annotations

import hashlib
import json
import threading
import urllib.error
import urllib.request
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional

import pytest

from openontology.dsl import (
    Actor,
    AgentInterface,
    Entity,
    Ontology,
    Ref,
    Role,
    Service,
    ServiceInterface,
    TxContext,
    Value,
    WorkItem,
    _contains_entity_or_ref,
    action,
    field,
    op,
    readonly,
    skill,
)
from openontology.mcp._identity_roster import select_ref_option_price
from openontology.mcp.builder_tools import check_pim_gates, inspect_ontology
from openontology.mcp.fde_tools import verify_differential_falsification
from openontology.mcp.m0_tools import create_m0_mcp_server
from openontology.mcp.workbench_harness import build_workbench_server
from openontology.runtime import (
    CallableSnapshotProbe,
    DifferentialFalsifier,
    OntologyRuntime,
    ServiceAdapter,
)
from openontology.runtime.falsifier import _norm_compare


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_multitenant_runtime_module(tmp_path: Path, name: str = "mt_v3_demo.py") -> Path:
    mod_file = tmp_path / name
    mod_file.write_text(
        '''from __future__ import annotations
from decimal import Decimal
from typing import Optional
from openontology.dsl import (
    Actor, AgentInterface, Entity, Ontology, Ref, Role, Service, ServiceInterface,
    TxContext, Value, WorkItem, action, field, op, readonly, skill,
)
from openontology.runtime import CallableSnapshotProbe, OntologyRuntime, ServiceAdapter

onto = Ontology("mt_v3_demo", description="多租户设备业务测试")

class ApprovalResult(Value):
    approved: bool = field(description="是否同意")

@onto.entity
class CatalogItem(Entity):
    """设备目录"""
    __transitions__ = {"active": ("retired",), "retired": ()}
    __state_labels__ = {"active": "在售", "retired": "已退市"}
    item_code: str = field(primary_key=True, description="目录编号")
    name: str = field(description="名称")
    category: str = field(
        default="heavy_unit",
        choices=("heavy_unit", "light_unit"),
        choice_labels={"heavy_unit": "重型机组", "light_unit": "轻型机组"},
        description="品类",
    )
    list_price: Decimal = field(default=Decimal("500.00"), description="挂牌价")
    sales_floor_price: Decimal = field(default=Decimal("320.00"), description="底价")
    secret_cost: Decimal = field(default=Decimal("280.00"), masked=True, description="成本密价")
    status: str = field(default="active", description="状态")

    @action(roles=("OpsRole",), description="永久退市")
    def retire_item(self, tx: TxContext) -> str:
        if self.status != "active":
            raise ValueError("仅在售可退市")
        self.status = "retired"
        return self.item_code

@onto.entity
class AlphaDoc(Entity):
    """采购类单据"""
    alpha_id: str = field(primary_key=True, description="甲单号")
    region: str = field(rls_tag=True, description="大区")
    title: str = field(description="甲类专属事由")
    bank_acct: str = field(default="6228480011223344556", masked=True, description="结算账号")

@onto.entity
class BetaDoc(Entity):
    """租赁类单据"""
    __transitions__ = {"draft": ("approved",), "approved": ()}
    __state_labels__ = {"draft": "草稿", "approved": "已核准"}
    beta_id: str = field(primary_key=True, description="乙单号")
    region: str = field(rls_tag=True, description="大区")
    title: str = field(description="乙类项目名称")
    item_code: Ref.where(CatalogItem, status="active") = field(description="关联目录")
    status: str = field(default="draft", description="状态")

@onto.entity
class ReviewItem(WorkItem):
    """评审待办"""
    __result_model__ = ApprovalResult

@onto.role
class OpsRole(Role):
    """区域业务专员"""

@onto.role
class ReviewerRole(Role):
    """区域风控专员"""
    allowed_actions = ("OpsService.approve_beta",)

@onto.agent_interface
class ReviewBoardOrgan(AgentInterface):
    """评审委员会"""
    trust = "organ"
    @skill
    def review_doc(self, doc_id: str) -> dict:
        """审批单据"""
        ...

@onto.service_interface
class ExtPayApi(ServiceInterface):
    """外部支付接口"""
    @op(description="发起外部结算")
    def pay(self, ref_id: str) -> dict: ...

    @readonly
    @op(description="查询外部余额")
    def balance(self, ref_id: str) -> dict: ...

@onto.service
class OpsService(Service):
    @op(roles=("OpsRole",), description="创建乙类单据")
    def create_beta(
        self,
        tx: TxContext,
        beta_id: str,
        region: str,
        title: str,
        item_code: Optional[Ref.where(CatalogItem, status="active")] = None,
    ) -> str:
        tx.add(BetaDoc(beta_id=beta_id, region=region, title=title, item_code=item_code or "CAT-1"))
        return beta_id

    @op(roles=("OpsRole",), description="核准并外发结算")
    def approve_beta(self, tx: TxContext, beta_id: str) -> str:
        b = tx.require(BetaDoc, beta_id)
        if b.status != "draft":
            raise ValueError("仅草稿可核准")
        self._mark_approved(b)
        tx.emit_service_call(ExtPayApi, "pay", params={"ref_id": beta_id})
        return beta_id

    def _mark_approved(self, doc: BetaDoc) -> None:
        doc.status = "approved"

@onto.service
class PublicDesk(Service):
    public = True
    @readonly
    @op(description="公开查询")
    def ping(self, rx) -> dict:
        return {"ok": True}

class _ExtImpl:
    def __init__(self) -> None:
        self.pay_calls: list[dict] = []
    def pay(self, ref_id: str) -> dict:
        self.pay_calls.append({"ref_id": ref_id})
        return {"ok": True, "ref_id": ref_id}
    def balance(self, ref_id: str) -> dict:
        return {"ref_id": ref_id, "bank_acct": "6228480011223344556", "echo_secret": "6228480011223344556"}

@onto.action(roles=("admin",), description="初始化种子数据")
def seed_all(tx: TxContext) -> str:
    if not tx.query(CatalogItem):
        tx.add(CatalogItem(item_code="CAT-1", name="一号机组", category="heavy_unit"))
        tx.add(AlphaDoc(alpha_id="A-E-1", region="CN-EAST", title="华东甲单"))
        tx.add(AlphaDoc(alpha_id="A-W-1", region="CN-WEST", title="华西甲单"))
        tx.add(BetaDoc(beta_id="B-E-1", region="CN-EAST", title="华东乙单", item_code="CAT-1"))
        tx.add(BetaDoc(beta_id="B-W-1", region="CN-WEST", title="华西乙单", item_code="CAT-1"))
        tx.add(ReviewItem(
            item_id="WI-E-POOL", from_role="OpsRole", to_target="ReviewerRole",
            operation="review", summary="华东池内待办", payload={"beta_id": "B-E-1", "title": "华东乙单"},
            status="OPEN", rls_scope={"region": "CN-EAST"},
        ))
        tx.add(ReviewItem(
            item_id="WI-E-MINE", from_role="OpsRole", to_target="ReviewerRole",
            operation="review", summary="华东个人在办", payload={"beta_id": "B-E-1", "title": "华东乙单"},
            status="IN_PROGRESS", claimed_by="ru:east_1", rls_scope={"region": "CN-EAST"},
        ))
        tx.add(ReviewItem(
            item_id="WI-W-POOL", from_role="OpsRole", to_target="ReviewerRole",
            operation="review", summary="华西池内待办", payload={"beta_id": "B-W-1", "title": "华西乙单"},
            status="OPEN", rls_scope={"region": "CN-WEST"},
        ))
        tx.add(ReviewItem(
            item_id="WI-MB-E", from_role="OpsRole", to_target="ReviewBoardOrgan",
            operation="review_doc", summary="评审华东乙单", payload={"beta_id": "B-E-1", "title": "华东乙单"},
            status="OPEN", rls_scope={},
        ))
    return "ok"

def build_runtime(*, db_url: str | None = None, adapter_state_dir: str | None = None) -> OntologyRuntime:
    rt = OntologyRuntime(onto, db_url=db_url or "sqlite:///:memory:")
    rt.bind("ExtPayApi", ServiceAdapter(_ExtImpl()))
    if not rt.actors.list():
        rt.actors.register(actor_id="ops:east_1", display_name="东区专员甲", target_name="OpsRole", rls_tags={"region": "CN-EAST"})
        rt.actors.register(actor_id="ops:west_1", display_name="西区专员乙", target_name="OpsRole", rls_tags={"region": "CN-WEST"})
        rt.actors.register(actor_id="ru:east_1", display_name="东区风控甲", target_name="ReviewerRole", rls_tags={"region": "CN-EAST"})
        rt.actors.register(actor_id="ru:west_1", display_name="西区风控乙", target_name="ReviewerRole", rls_tags={"region": "CN-WEST"})
        rt.actors.register(actor_id="organ:board_1", display_name="评委甲", target_name="ReviewBoardOrgan", target_kind="organ", rls_tags={})
    admin_sdk = rt.osdk(Actor(actor_id="seed", role="admin", unmasked=True))
    if not admin_sdk.objects(CatalogItem).all():
        admin_sdk.actions.invoke("seed_all")
    return rt
''',
        encoding="utf-8",
    )
    return mod_file


def test_p0_1_and_p1_1_identity_directory_surface_tenant_path_and_pending_counts(tmp_path: Path) -> None:
    mod_file = _write_multitenant_runtime_module(tmp_path)
    db_file = tmp_path / "mt_dir.sqlite3"
    srv = create_m0_mcp_server(allow_admin=False, switcher_mode="directory")
    try:
        r_east = srv.call_tool("open_session", {
            "runtime_module": str(mod_file), "role": "OpsRole", "actor_id": "ops:east_1",
            "rls_tags": {"region": "CN-EAST"}, "mode": "live", "db_path": str(db_file),
        })
        r_west = srv.call_tool("open_session", {
            "runtime_module": str(mod_file), "role": "OpsRole", "actor_id": "ops:west_1",
            "rls_tags": {"region": "CN-WEST"}, "mode": "live", "db_path": str(db_file),
        })
        r_pub = srv.call_tool("open_session", {
            "runtime_module": str(mod_file), "surface": "public", "mode": "live", "db_path": str(db_file),
        })
        r_mb = srv.call_tool("open_session", {
            "runtime_module": str(mod_file), "surface": "mailbox", "role": "ReviewBoardOrgan",
            "actor_id": "organ:board_1", "mode": "live", "db_path": str(db_file),
        })
        assert r_east["ok"] and r_west["ok"] and r_pub["ok"] and r_mb["ok"]

        # 1. public & mailbox MUST be hard-rejected from identity_directory
        pub_dir = srv.call_tool("world_ops", {"session_id": r_pub["data"]["session_id"], "op": "identity_directory"})
        assert pub_dir["ok"] is False and pub_dir["error"] == "IDENTITY_DIRECTORY_FORBIDDEN"
        mb_dir = srv.call_tool("world_ops", {"session_id": r_mb["data"]["session_id"], "op": "identity_directory"})
        assert mb_dir["ok"] is False and mb_dir["error"] == "IDENTITY_DIRECTORY_FORBIDDEN"

        # 2. CN-EAST role sees ONLY CN-EAST actors/sessions, zero host paths, and accurate non-zero pending counts!
        east_dir = srv.call_tool("world_ops", {"session_id": r_east["data"]["session_id"], "op": "identity_directory"})
        assert east_dir["ok"] is True, east_dir
        d = east_dir["data"]
        # Zero host filesystem path leakage
        dumped = json.dumps(d, ensure_ascii=False)
        assert str(tmp_path) not in dumped
        assert all("runtime_module" not in s and "db_path" not in s for s in d["sessions"])
        assert "runtime_module" not in d["roster"] and "db_path" not in d["roster"]
        # Zero CN-WEST session or actor leakage
        assert all(s["actor_id"] != "ops:west_1" for s in d["sessions"])
        roster_aids = {a["actor_id"] for g in d["roster"]["internal_roles"] for a in g["actors"]}
        assert "ops:east_1" in roster_aids and "ru:east_1" in roster_aids
        assert "ops:west_1" not in roster_aids and "ru:west_1" not in roster_aids
        # Multi-tenant pending counts are accurate (NOT 0 and NOT aggregating CN-WEST!)
        rev_grp = next(g for g in d["roster"]["internal_roles"] if g["role"] == "ReviewerRole")
        assert rev_grp["pool_pending"] == 1
        assert rev_grp["total_pending"] == 2
        ru_east = next(a for a in rev_grp["actors"] if a["actor_id"] == "ru:east_1")
        assert ru_east["personal_pending"] == 1

        # 3. Mailbox per-entity payload_field_labels prevents cross-entity title collision (BetaDoc != AlphaDoc)
        mb_inbox = srv.call_tool("work_items", {"session_id": r_mb["data"]["session_id"], "op": "inbox"})
        assert mb_inbox["ok"] is True
        mb_item = mb_inbox["data"]["card"]["payload"]["inbox"]["items"][0]
        assert mb_item["payload_field_labels"]["title"] == "乙类项目名称"

        # 4. Ref dropdown applies choice_labels (重型机组, NOT heavy_unit) & Outbox/retire actions use style="danger"
        form_res = srv.call_tool("dry_run_action", {
            "session_id": r_east["data"]["session_id"], "action": "OpsService.create_beta", "params": {}, "form_only": True,
        })
        item_opts = form_res["data"]["card"]["payload"]["input_schema"]["properties"]["item_code"]["x-oo-options"]
        assert any("重型机组" in o["label"] and "heavy_unit" not in o["label"] for o in item_opts)
        q_beta = srv.call_tool("query_objects", {
            "session_id": r_east["data"]["session_id"], "entity": "BetaDoc", "where": {"beta_id": "B-E-1"},
        })
        avail_beta = q_beta["data"]["card"]["payload"]["available_actions"]
        approve_act = next(a for a in avail_beta if a["action"] == "OpsService.approve_beta")
        assert approve_act["style"] == "primary" and approve_act["requires_confirm"] is True
        q_cat = srv.call_tool("query_objects", {
            "session_id": r_east["data"]["session_id"], "entity": "CatalogItem", "where": {"item_code": "CAT-1"},
        })
        retire_act = next(a for a in q_cat["data"]["card"]["payload"]["available_actions"] if a["action"] == "CatalogItem.retire_item")
        assert retire_act["style"] == "danger" and retire_act["requires_confirm"] is True
    finally:
        srv.session_manager.close_all()


def test_p0_3_and_p1_4_production_lock_sandbox_peer_and_lru_survival(tmp_path: Path) -> None:
    mod_file = _write_multitenant_runtime_module(tmp_path, "mt_v3_lock.py")
    db_file = tmp_path / "mt_lock.sqlite3"

    # A. production mode WITHOUT locked_actor still hard-locks after first session
    srv_prod = create_m0_mcp_server(allow_admin=False, switcher_mode="production")
    try:
        r1 = srv_prod.call_tool("open_session", {
            "runtime_module": str(mod_file), "role": "OpsRole", "actor_id": "ops:east_1",
            "rls_tags": {"region": "CN-EAST"}, "mode": "live", "db_path": str(db_file),
        })
        assert r1["ok"] is True
        assert r1["data"]["switcher_mode"] == "production"
        # Switching to another actor, sandbox mode, or mailbox surface MUST be blocked
        r_other = srv_prod.call_tool("open_session", {
            "runtime_module": str(mod_file), "role": "OpsRole", "actor_id": "ops:west_1",
            "rls_tags": {"region": "CN-WEST"}, "mode": "live", "db_path": str(db_file),
        })
        assert r_other["ok"] is False and r_other["error"] == "ACTOR_LOCKED_MISMATCH"
        r_sb = srv_prod.call_tool("open_session", {
            "runtime_module": str(mod_file), "role": "OpsRole", "actor_id": "ops:east_1",
            "rls_tags": {"region": "CN-EAST"}, "mode": "sandbox", "db_path": str(db_file),
        })
        assert r_sb["ok"] is False and r_sb["error"] == "ACTOR_LOCKED_MISMATCH"
    finally:
        srv_prod.session_manager.close_all()

    # B. sandbox_peer_session_id strict validation + LRU eviction shared sandbox survival + intercepts persistence
    srv_dir = create_m0_mcp_server(allow_admin=False, switcher_mode="directory", max_live_workers=2)
    try:
        sb_east = srv_dir.call_tool("open_session", {
            "runtime_module": str(mod_file), "role": "OpsRole", "actor_id": "ops:east_1",
            "rls_tags": {"region": "CN-EAST"}, "mode": "sandbox", "db_path": str(db_file),
        })
        assert sb_east["ok"] is True
        sb_sid = sb_east["data"]["session_id"]
        sb_wid = sb_east["data"]["world_id"]
        # Trigger an intercepted external write in sandbox
        act_res = srv_dir.call_tool("invoke_action", {
            "session_id": sb_sid, "action": "OpsService.approve_beta", "params": {"beta_id": "B-E-1"},
        })
        assert act_res["ok"] is True

        # Invalid peer -> explicit error (no silent fallback)
        bad_peer = srv_dir.call_tool("open_session", {
            "runtime_module": str(mod_file), "role": "ReviewerRole", "actor_id": "ru:east_1",
            "rls_tags": {"region": "CN-EAST"}, "mode": "sandbox", "sandbox_peer_session_id": "m0_nonexistent",
        })
        assert bad_peer["ok"] is False and bad_peer["error"] == "SANDBOX_PEER_NOT_FOUND"

        # Cross-tenant peer -> explicit error
        cross_peer = srv_dir.call_tool("open_session", {
            "runtime_module": str(mod_file), "role": "ReviewerRole", "actor_id": "ru:west_1",
            "rls_tags": {"region": "CN-WEST"}, "mode": "sandbox", "sandbox_peer_session_id": sb_sid,
        })
        assert cross_peer["ok"] is False and cross_peer["error"] == "SANDBOX_PEER_TENANT_MISMATCH"

        # Valid same-tenant peer joins sandbox
        sb_peer = srv_dir.call_tool("open_session", {
            "role": "ReviewerRole", "actor_id": "ru:east_1", "rls_tags": {"region": "CN-EAST"},
            "mode": "sandbox", "sandbox_peer_session_id": sb_sid,
        })
        assert sb_peer["ok"] is True and sb_peer["data"]["world_id"] == sb_wid
        peer_sid = sb_peer["data"]["session_id"]

        # Open 2 live sessions to force LRU eviction of both sandbox workers (max_live_workers=2)
        l1 = srv_dir.call_tool("open_session", {
            "runtime_module": str(mod_file), "role": "OpsRole", "actor_id": "ops:east_1",
            "rls_tags": {"region": "CN-EAST"}, "mode": "live", "db_path": str(db_file),
        })
        l2 = srv_dir.call_tool("open_session", {
            "runtime_module": str(mod_file), "role": "OpsRole", "actor_id": "ops:west_1",
            "rls_tags": {"region": "CN-WEST"}, "mode": "live", "db_path": str(db_file),
        })
        assert l1["ok"] and l2["ok"]
        # Close owner sandbox session while peer is evicted -> shared sandbox_dir MUST survive!
        cl = srv_dir.call_tool("world_ops", {"session_id": sb_sid, "op": "close"})
        assert cl["ok"] is True
        # Rehydrate peer -> still in sandbox world_id (NOT live) and still sees persisted sandbox_intercepts!
        ic = srv_dir.call_tool("world_ops", {"session_id": peer_sid, "op": "sandbox_intercepts"})
        assert ic["ok"] is True
        assert ic["data"]["sandbox_isolated"] is True
        assert ic["data"]["count"] >= 1
    finally:
        srv_dir.session_manager.close_all()


def test_p0_2_p0_4_p1_3_falsifier_zero_db_pollution_masking_and_rbac(tmp_path: Path) -> None:
    mod_file = _write_multitenant_runtime_module(tmp_path, "mt_v3_falsify.py")
    db_file = tmp_path / "persisted_brain.sqlite3"
    # Build persisted DB first
    import importlib.util

    spec = importlib.util.spec_from_file_location("_mt_falsify_seed", str(mod_file))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    rt0 = mod.build_runtime(db_url=f"sqlite:///{db_file}")
    rt0.close()
    sha_before = _sha256_file(db_file)

    # 1. verify_differential_falsification on persistent db_path MUST NOT touch a single byte of db_file!
    rep = verify_differential_falsification(
        str(mod_file),
        db_path=str(db_file),
        run_bfs_exploration=True,
        run_adversarial=True,
        max_bfs_steps=15,
    )
    assert _sha256_file(db_file) == sha_before
    # Track 2 RBAC must NOT false-positive on ReviewerRole (allowed via Role.allowed_actions)
    assert rep["adversarial_escapes"] == 0, rep["counterexamples"]

    # 2. Masked field mismatch & entity_missing_in_brain MUST NOT leak plaintext in report,
    #    and unknown snapshot key / missing __aggregates__ MUST return FALSIFIED
    rt = mod.build_runtime(db_url="sqlite:///:memory:")
    try:
        bad_mask_probe = CallableSnapshotProbe(
            snapshot_m0_fn=lambda: {
                "AlphaDoc": [
                    {"alpha_id": "A-E-1", "bank_acct": "6228480099999999999"},
                    {"alpha_id": "A-GHOST", "bank_acct": "6228480088888888888", "title": "幽灵单"},
                ],
                "bogus_aggregates_key": {"total": 1},
            },
            brain_aggregates_fn=lambda _rt: {"total": 1},
        )
        frep = DifferentialFalsifier().evaluate(rt, probe=bad_mask_probe, run_bfs_exploration=False, run_adversarial=False)
        assert frep.verdict == "FALSIFIED"
        raw_json = json.dumps(frep.to_dict(), ensure_ascii=False)
        assert "6228480011223344556" not in raw_json
        assert "6228480099999999999" not in raw_json
        assert "6228480088888888888" not in raw_json
        scopes = {m.get("scope") for m in frep.coverage.homomorphism_mismatches}
        assert "unknown_snapshot_key" in scopes
        assert "missing_aggregates_key" in scopes
        assert "field_mismatch" in scopes
        assert "entity_missing_in_brain" in scopes
    finally:
        rt.close()

    # 3. _norm_compare preserves high precision & parses numeric strings
    assert _norm_compare(Decimal("0.001")) != _norm_compare(Decimal("0.002"))
    assert _norm_compare("100.00") == _norm_compare(Decimal("100"))
    assert _norm_compare("00123") != _norm_compare("123")


def test_p1_8_full_chain_stored_masked_redaction_outbox_sync_and_readonly() -> None:
    onto = Ontology("mask_chain_v3")

    @onto.entity
    class Vendor(Entity):
        vendor_id: str = field(primary_key=True)
        bank_acct: str = field(masked=True)

    @onto.role
    class FinanceRole(Role):
        can_delegate_to = ("BankApi",)

    @onto.service_interface
    class BankApi(ServiceInterface):
        @op(description="异步打款")
        def async_pay(self, account_ref: str) -> dict: ...

        @op(description="同步打款")
        def sync_pay(self, account_ref: str) -> dict: ...

        @readonly
        @op(description="查余额")
        def check_balance(self, account_ref: str) -> dict: ...

    @onto.action(roles=("FinanceRole",), description="发起异步打款")
    def trigger_pay(tx: TxContext, vendor_id: str) -> str:
        tx.emit_service_call(
            BankApi,
            "async_pay",
            params={"account_ref": f"acct:{vendor_id}"},
            dead_letter_role="FinanceRole",
            max_retries=1,
        )
        return vendor_id

    SECRET = "6228480077665544332"

    class _LeakyBankImpl:
        def async_pay(self, account_ref: str) -> dict:
            raise ConnectionError(f"503 upstream failed for acct={SECRET} ({account_ref})")

        def sync_pay(self, account_ref: str) -> dict:
            return {"status": "ok", "bank_acct": SECRET, "echo_acct": SECRET}

        def check_balance(self, account_ref: str) -> dict:
            return {"balance": "100.00", "bank_acct": SECRET, "renamed_echo": SECRET}

    rt = OntologyRuntime(onto, db_url="sqlite:///:memory:")
    rt.bind("BankApi", ServiceAdapter(_LeakyBankImpl()))
    try:
        admin = rt.osdk(Actor(actor_id="admin", role="admin", unmasked=True))
        with rt._session_factory() as s:
            with s.begin():
                s.add(Vendor(vendor_id="V1", bank_acct=SECRET))
        fin_actor = Actor(actor_id="fin:1", role="FinanceRole", unmasked=False)
        fin = rt.osdk(fin_actor)

        # 1. ServiceOutbox failure & DEAD_LETTER WorkItem scrub stored-entity masked value even when NOT in params!
        fin.actions.invoke("trigger_pay", vendor_id="V1")
        obs = rt.outbox_records(mode="async_outbox", actor=fin_actor)
        assert len(obs) == 1 and obs[0]["status"] == "DEAD_LETTER"
        assert SECRET not in str(obs[0]["error_message"])
        dlq_items = admin.objects(WorkItem).where(operation="outbox_dead_letter").all()
        assert len(dlq_items) == 1
        assert SECRET not in json.dumps(dlq_items[0].to_dict(), ensure_ascii=False)

        # 2. invoke_external sync return redacts BOTH named masked key AND renamed echo key for unmasked=False!
        ext_res = fin.invoke_external(BankApi, "sync_pay", account_ref="acct:V1")
        assert ext_res.status == "COMPLETED"
        assert SECRET not in json.dumps(ext_res.result, ensure_ascii=False)
        assert ext_res.result["bank_acct"] == "***"
        assert ext_res.result["echo_acct"] == "***"

        # 3. sdk.call_readonly redacts BOTH named masked key AND renamed echo key for unmasked=False!
        ro_res = fin.call_readonly(BankApi, "check_balance", account_ref="acct:V1")
        assert SECRET not in json.dumps(ro_res, ensure_ascii=False)
        assert ro_res["bank_acct"] == "***"
        assert ro_res["renamed_echo"] == "***"
    finally:
        rt.close()


def test_p1_2_p1_6_p1_7_p2_ref_hoisting_floor_price_fsm_helper_and_workbench_csrf(tmp_path: Path) -> None:
    mod_file = _write_multitenant_runtime_module(tmp_path, "mt_v3_gates.py")
    # Pure PIM module (without runtime import) for Gate 1-7 check
    pim_file = tmp_path / "mt_v3_pim_only.py"
    pim_text = mod_file.read_text(encoding="utf-8")
    pim_text = pim_text.replace("from openontology.runtime import CallableSnapshotProbe, OntologyRuntime, ServiceAdapter\n", "")
    pim_text = pim_text.split("def build_runtime(")[0]
    pim_file.write_text(pim_text, encoding="utf-8")

    # 1. Optional[Ref.where(...)] hoisted to top-level schema + inspect_ontology exposes ref_where + FSM private helper
    gates = check_pim_gates(str(pim_file), check_subprocess_isolation=False)
    assert gates["passed"] is True, gates
    assert not any(w.get("gate") == "FSM_Edge_Reachability" for w in gates.get("warnings", [])), gates
    desc = inspect_ontology(str(pim_file))
    assert desc["entities"]["BetaDoc"]["ref_where"] == {"item_code": {"status": "active"}}
    create_props = desc["services"]["OpsService"]["operations"]["create_beta"]["inputSchema"]["properties"]
    assert create_props["item_code"]["x-oo-ref-entity"] == "CatalogItem"
    assert create_props["item_code"]["x-oo-ref-where"] == {"status": "active"}

    # 2. Gate 7 string annotation detector catches Ref.where(...) and Ref.with_price(...)
    assert _contains_entity_or_ref('Ref.where(Partner, kind="supplier")', {}) is True
    assert _contains_entity_or_ref('Optional[Ref.with_price(Product, "list_price")]', {}) is True

    # 3. Non-prefix floor price (sales_floor_price) MUST NEVER leak via select_ref_option_price
    row = {"sales_floor_price": Decimal("80.00"), "name": "Item"}
    assert select_ref_option_price(row, set(), action_context="create_sales_order") is None

    # 4. workbench_harness XSS escaping + CSRF/Content-Type/Origin enforcement
    httpd, srv, _sc, _db, _sync = build_workbench_server(str(mod_file), port=0, db_path=tmp_path / "wb.sqlite3")
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        # Missing CSRF token -> 403
        req_no_tok = urllib.request.Request(
            f"http://127.0.0.1:{port}/rpc",
            data=b'{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}',
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(req_no_tok, timeout=5)
        assert exc_info.value.code == 403

        # Wrong Content-Type -> 415
        req_ct = urllib.request.Request(
            f"http://127.0.0.1:{port}/rpc",
            data=b'{}',
            headers={"Content-Type": "text/plain", "X-OO-CSRF-Token": httpd.csrf_token},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_ct:
            urllib.request.urlopen(req_ct, timeout=5)
        assert exc_ct.value.code == 415

        # Cross-origin Origin -> 403
        req_orig = urllib.request.Request(
            f"http://127.0.0.1:{port}/rpc",
            data=b'{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}',
            headers={
                "Content-Type": "application/json",
                "Origin": "https://evil.example",
                "X-OO-CSRF-Token": httpd.csrf_token,
            },
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_orig:
            urllib.request.urlopen(req_orig, timeout=5)
        assert exc_orig.value.code == 403

        # Valid same-origin + CSRF token + application/json -> 200
        req_ok = urllib.request.Request(
            f"http://127.0.0.1:{port}/rpc",
            data=b'{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}',
            headers={
                "Content-Type": "application/json",
                "Origin": f"http://127.0.0.1:{port}",
                "X-OO-CSRF-Token": httpd.csrf_token,
            },
            method="POST",
        )
        with urllib.request.urlopen(req_ok, timeout=5) as resp:
            assert resp.status == 200
    finally:
        httpd.shutdown()
        httpd.server_close()
        srv.session_manager.close_all()


def test_round_v3_r3_optional_array_prefill_and_four_p2_ratchets(tmp_path: Path) -> None:
    """Round v3-R3 ratchets:
    1. Entity detail action prefill populates REQUIRED list[Value] from child rows,
       NEVER optional / default-empty / nullable list[Value].
    2. falsifier._derive_probe_actor reads runtime.actors.list(...) even on empty DB.
    3. _persisted_entry_allowed enforces _production_bound_lock on persisted sessions.
    4. sandbox_intercepts.jsonl is redacted before disk write and chmod 0o600.
    5. Gate 7 _contains_entity_or_ref inspects ForwardRef.__forward_arg__ (Optional['Ref.where(...)']).
    """
    import stat
    from typing import ForwardRef, Optional as _Opt
    from openontology.runtime.falsifier import _derive_probe_actor

    # 1. Entity with child table + required list[Value] action vs optional list[Value] action
    r3_mod = tmp_path / "r3_child_prefill.py"
    r3_mod.write_text(
        '''from __future__ import annotations
from decimal import Decimal
from typing import Optional
from openontology.dsl import (
    Actor, Entity, Ontology, Ref, Role, Service, ServiceInterface,
    TxContext, Value, action, field, op,
)
from openontology.runtime import OntologyRuntime, ServiceAdapter

onto = Ontology("r3_prefill_demo")

class LineInput(Value):
    line_id: str = field(description="明细编号")
    qty: int = field(description="数量")

class DeductionInput(Value):
    line_id: str = field(description="明细编号")
    reason: str = field(description="核减原因")

@onto.entity
class MasterDoc(Entity):
    doc_id: str = field(primary_key=True, description="主单号")
    region: str = field(rls_tag=True, description="大区")
    secret_acct: str = field(default="6228489999888877776", masked=True, description="加密账号")
    status: str = field(default="open", description="状态")

@onto.entity
class MasterLine(Entity):
    line_id: str = field(primary_key=True, description="明细编号")
    doc_id: Ref[MasterDoc] = field(description="主单号")
    qty: int = field(default=1, description="数量")
    reason: str = field(default="", description="备注")

@onto.role
class ReviewRole(Role):
    """审核岗"""

@onto.service_interface
class ExtBank(ServiceInterface):
    @op(description="发起外发")
    def send(self, doc_id: str, account: str) -> dict: ...

@onto.service
class DocSvc(Service):
    @op(roles=("ReviewRole",), description="全量修订明细")
    def amend_lines(self, tx: TxContext, doc_id: str, lines: list[LineInput]) -> str:
        return doc_id

    @op(roles=("ReviewRole",), description="风控初审")
    def underwrite(
        self,
        tx: TxContext,
        doc_id: str,
        decision: str,
        deductions: list[DeductionInput] = (),
        extra_notes: Optional[list[DeductionInput]] = None,
    ) -> str:
        return doc_id

    @op(roles=("ReviewRole",), description="触发外发")
    def dispatch(self, tx: TxContext, doc_id: str) -> str:
        d = tx.require(MasterDoc, doc_id)
        tx.emit_service_call(ExtBank, "send", params={"doc_id": doc_id, "account": d.secret_acct})
        return doc_id

@onto.action(roles=("admin",), description="初始化")
def seed_r3(tx: TxContext) -> str:
    if not tx.query(MasterDoc):
        tx.add(MasterDoc(doc_id="M-1", region="CN-EAST"))
        tx.add(MasterLine(line_id="L-1", doc_id="M-1", qty=2, reason=""))
        tx.add(MasterLine(line_id="L-2", doc_id="M-1", qty=3, reason=""))
    return "ok"

def build_runtime(*, db_url: str | None = None, adapter_state_dir: str | None = None) -> OntologyRuntime:
    rt = OntologyRuntime(onto, db_url=db_url or "sqlite:///:memory:")
    rt.bind("ExtBank", ServiceAdapter({"send": lambda doc_id, account: {"ok": True}}))
    if not rt.actors.list():
        rt.actors.register(actor_id="rev:east_1", display_name="东区审核甲", target_name="ReviewRole", rls_tags={"region": "CN-EAST"})
        rt.actors.register(actor_id="rev:west_1", display_name="西区审核乙", target_name="ReviewRole", rls_tags={"region": "CN-WEST"})
    sdk = rt.osdk(Actor(actor_id="seed", role="admin", unmasked=True))
    if not sdk.objects(MasterDoc).all():
        sdk.actions.invoke("seed_r3")
    return rt
''',
        encoding="utf-8",
    )

    db_file = tmp_path / "r3.sqlite3"
    store_file = tmp_path / "sessions.json"
    srv = create_m0_mcp_server(allow_admin=False, switcher_mode="directory", session_store_path=store_file)
    try:
        r_sb = srv.call_tool("open_session", {
            "runtime_module": str(r3_mod), "role": "ReviewRole", "actor_id": "rev:east_1",
            "rls_tags": {"region": "CN-EAST"}, "mode": "sandbox", "db_path": str(db_file),
        })
        assert r_sb["ok"] is True, r_sb
        sb_sid = r_sb["data"]["session_id"]

        # Query entity detail card
        det = srv.call_tool("query_objects", {"session_id": sb_sid, "entity": "MasterDoc", "primary_key": "M-1"})
        assert det["ok"] is True, det
        avail = {a["action"]: a for a in det["data"]["card"]["payload"]["available_actions"]}
        # Required list[Value] (amend_lines.lines) MUST be prefilled with the 2 existing child rows
        assert "amend_lines" in str(avail)
        amend_act = avail["DocSvc.amend_lines"]
        assert len((amend_act.get("suggested_params") or {}).get("lines") or []) == 2
        # Optional / default-empty / nullable list[Value] (underwrite.deductions & extra_notes) MUST NOT be prefilled!
        uw_act = avail["DocSvc.underwrite"]
        uw_sugg = uw_act.get("suggested_params") or {}
        assert "deductions" not in uw_sugg, f"Optional list[Value] must not be prefilled: {uw_sugg}"
        assert "extra_notes" not in uw_sugg, f"Nullable list[Value] must not be prefilled: {uw_sugg}"

        # 4. Sandbox intercepts on disk MUST redact masked values and enforce 0o600 permissions
        disp = srv.call_tool("invoke_action", {"session_id": sb_sid, "action": "DocSvc.dispatch", "params": {"doc_id": "M-1"}})
        assert disp["ok"] is True, disp
        rec = srv.session_manager._sessions[sb_sid]
        intercept_files = list(Path(rec.sandbox_dir).rglob("sandbox_intercepts.jsonl"))
        assert intercept_files, "sandbox_intercepts.jsonl must exist"
        raw_disk = intercept_files[0].read_text(encoding="utf-8")
        assert "6228489999888877776" not in raw_disk, f"Masked secret leaked to disk intercepts: {raw_disk}"
        assert "***" in raw_disk
        fmode = stat.S_IMODE(intercept_files[0].stat().st_mode)
        assert fmode == 0o600, f"Expected 0o600 permissions, got {oct(fmode)}"

        # Seed a second persisted session for rev:west_1 to test production lock persisted filtering below
        r_west = srv.call_tool("open_session", {
            "runtime_module": str(r3_mod), "role": "ReviewRole", "actor_id": "rev:west_1",
            "rls_tags": {"region": "CN-WEST"}, "mode": "live", "db_path": str(db_file),
        })
        assert r_west["ok"] is True
    finally:
        srv.session_manager.close_all()

    # 3. _persisted_entry_allowed enforces _production_bound_lock even when locked_actor is None
    srv_prod = create_m0_mcp_server(allow_admin=False, switcher_mode="production", session_store_path=store_file)
    try:
        r_p = srv_prod.call_tool("open_session", {
            "runtime_module": str(r3_mod), "role": "ReviewRole", "actor_id": "rev:east_1",
            "rls_tags": {"region": "CN-EAST"}, "mode": "live", "db_path": str(db_file),
        })
        assert r_p["ok"] is True
        listed_sessions = srv_prod.session_manager.list_sessions()
        aids = {s["actor_id"] for s in listed_sessions}
        assert "rev:east_1" in aids
        assert "rev:west_1" not in aids
    finally:
        srv_prod.session_manager.close_all()

    # 2. falsifier._derive_probe_actor resolves registered actor from runtime.actors even on empty DB
    import importlib.util

    spec = importlib.util.spec_from_file_location("_r3_empty_rt", str(r3_mod))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    empty_rt = OntologyRuntime(mod.onto, db_url="sqlite:///:memory:")
    try:
        empty_rt.actors.register(actor_id="rev:reg_only", display_name="登记专员", target_name="ReviewRole", rls_tags={"region": "CN-NORTH"})
        derived = _derive_probe_actor(empty_rt, "ReviewRole", prefix="bfs")
        assert derived.actor_id == "rev:reg_only"
        assert derived.rls_tags == {"region": "CN-NORTH"}
    finally:
        empty_rt.close()

    # 5. Gate 7 _contains_entity_or_ref catches ForwardRef inside Optional['Ref.where(...)']
    assert _contains_entity_or_ref(_Opt[ForwardRef('Ref.where(MasterDoc, status="open")')], {}) is True
    non_future_pub = tmp_path / "r3_non_future_pub.py"
    non_future_pub.write_text(
        '''from typing import Optional
from openontology.dsl import Entity, Ontology, Ref, Service, field, op, readonly

onto = Ontology("r3_nf_pub")

@onto.entity
class SecretDoc(Entity):
    doc_id: str = field(primary_key=True)
    status: str = "open"

@onto.service
class BadPubSvc(Service):
    public = True
    @readonly
    @op(description="泄露内部Ref")
    def leak(self, rx, doc_id: Optional['Ref.where(SecretDoc, status="open")'] = None) -> dict:
        return {}
''',
        encoding="utf-8",
    )
    from openontology.errors import GovernanceViolationError

    with pytest.raises(GovernanceViolationError) as exc_nf:
        check_pim_gates(str(non_future_pub), check_subprocess_isolation=False)
    assert exc_nf.value.code == "PUBLIC_SERVICE_ENTITY_LEAK"
