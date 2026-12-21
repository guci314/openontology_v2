"""Evaluator #3: FDE Integration Capability Evaluator (PSM Runtime + Adapters + ``openontology_fde`` MCP).

Evaluates whether OpenOntology's PSM Runtime layer (``OntologyRuntime``, ``RuntimeGateway``,
``BidirectionalSyncAdapter``, ``OrganAdapter``/``AgentAdapter``, ``SandboxAdapterGuard``,
``Clock``, and the 5 ``openontology_fde`` MCP tools) can reliably wire real heterogeneous
enterprise IT systems under failure, multi-tenancy, and security pressure.

Runs 5 real enterprise integration challenges and produces both deterministic hard-oracle
scores and a black-box Evidence Packet for an independent Enterprise IT Integration Architect
AI Judge (who NEVER reads framework source code).
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

from openontology import Actor, Entity, InvariantError, Ontology, Role, Service, ServiceInterface, TxContext, WorkItem, field, op
from openontology.mcp.fde_tools import create_fde_mcp_server
from openontology.runtime import BidirectionalSyncAdapter, OntologyRuntime, RuntimeGateway


FDE_ACTIVE_EXPLORER_PROMPT = """你是一位**真实的企业前线部署工程师（AI-FDE，正在把一套已建好的纯 PIM 大脑接入真实企业异构环境）**。
你不是事后看报告的审卷人，而是**亲自上手装配 Runtime、对接脏数据老 ERP、制造下游 503 故障、用 `openontology_fde` 工具探索边界并挑刺的真实使用者**。

### 严格黑盒边界
- **严禁**阅读 `openontology/` 下的平台源码实现（可查阅面向用户的 `oo-fde` 技能手册与公开导出 API）；
- 只读消费上游已建好的纯 PIM 文件（`{domain_file}`），绝不篡改纯 PIM 心灵！

### 你的主动探索任务（在一次性工作目录 `{scratch_dir}` 中完成）
1. **装配企业 Runtime 身体**：在 `{scratch_dir}/runtime/` 编写 `build_runtime(db_url=None, adapter_state_dir=None)`：
   - 绑定全部内部岗位 Role、外部 `ServiceInterface`（含遗留 ERP 异构 `BidirectionalSyncAdapter` 与外发 Webhook）、外部 `AgentInterface`；
   - 保证支持 `db_url` 文件持久化与 `adapter_state_dir` 状态持久化。
2. **用真实 `openontology_fde` 工具与压力脚本主动破坏与探索**：
   - 调用 `list_unbound_targets` 与 `verify_wiring` 检验装配完整性与持久化签名；
   - 调用 `verify_sync_adapter` 检验幂等回声抑制，并用**混入脏行的真实 ERP 批次**压测单行隔离、死信 `failed_rows` 与大脑独有字段保护；
   - 调用 `verify_push_flow` 跑通正向推流 + **+48 小时虚拟时钟推进实际触发 SLA 升级派单** + 前置失败 Fail-Fast；
   - 主动制造下游 503 网络故障，实测核心提交不回滚、失败投递入日志，以及下游恢复后 `retry_failed_dispatches()` 幂等重放；
   - 调用 `inspect_ledger` 与 `RuntimeGateway`，实测私有服务拦截与脱敏字段零明文泄漏。
3. **如实记录第一人称真实集成摩擦**：
   - 你在装配适配器、写字段映射、排查同步脏数据、调试 48h SLA 时钟、配置持久化或排查报错时，**哪一步最痛苦？哪项工具诊断不清晰？哪里缺通用框架支持？**
   - 按 6 个集成维度（1–5 分）打分，给出 **PASS / FAIL**，并输出按 **P0 / P1 / P2** 分级的 **PSM Runtime 与 FDE 通用平台能力缺口清单**。"""


FDE_BLACKBOX_JUDGE_PROMPT = """你是一位**资深的企业 IT 集成架构师兼前线交付总监（FDE Lead）**，正在独立验收一套名为 OpenOntology 的企业运行态与系统接线平台（**你完全不能也不应查看平台底层源码，只能依据下方真实的集成压测证据包做黑盒评审**）。

请从「真实企业上线时对接老旧 ERP/CRM/钉钉/飞书/银行网关，面对网络抖动、脏数据批量同步、外围写熔断、公网接口零内泄、审计账本脱敏与残缺接线防呆」的实战视角，严格审视证据包中的 5 大压测结果：
- Case F1：遗留系统双向同步、幂等回声抑制、脑内字段保护、批量脏行容错/死信表现
- Case F2：Post-Commit 自动推单、回滚零外发、以及外围 Adapter 抛网络超时异常时的恢复/重试/死信表现
- Case F3：沙盘外围写熔断（放行只读、拦截写入）与时钟推进 SLA 自动触发
- Case F4：对外公开网关 `RuntimeGateway` 边界隔离、私有服务阻断与 `inspect_ledger` 审计账本脱敏安全性
- Case F5：残缺接线（漏绑岗位/漏绑外部服务/漏支持持久化 `db_url`）的静态体检准确率

### 评分与输出要求
请按 6 个工程集成维度（1-5 分）打分并给出 **PASS / FAIL** 总体判定（存在任何 P0 或 P1 必须判 FAIL）：
1. **异构双向同步与幂等性**（防回声、保大脑字段、脏行隔离/死信）
2. **Post-Commit 推单与外围容错韧性**（回滚零泄漏、下游超时重试/死信队列/可观测性）
3. **沙盘熔断与虚拟时钟演练能力**（防误推真实生产系统、SLA 时钟推进）
4. **公网网关安全边界与审计合规**（私有服务/实体零穿透、账本脱敏防泄漏）
5. **FDE 静态体检与防呆完备度**（漏绑检测、持久化签名检查、可操作诊断）
6. **生产交付运维可观测性**（错误定位、重放排查、对账闭环）

最后输出按 **P0 阻断 / P1 重要能力缺口 / P2 体验优化** 分级的「PSM 运行态与 FDE 集成工具链演进需求清单」，每条写明：
- 问题现象（引用证据包事实）
- 生产上线风险（真实企业集成会出什么事故）
- 通用架构级改造建议（只谈能力契约，不编造源码行号）"""


_INCOMPLETE_RUNTIME_CODE = '''from __future__ import annotations
from openontology import AgentInterface, Entity, Ontology, Role, ServiceInterface, field, op, skill
from openontology.runtime import OntologyRuntime

mini = Ontology("incomplete_wiring_demo")

@mini.entity
class Order(Entity):
    order_id: str = field(primary_key=True)
    secret_card: str = field(default="", masked=True)

@mini.role
class OpsRole(Role):
    """运营岗位（故意未绑定）"""
    allowed_actions = ()

@mini.service_interface
class ErpApi(ServiceInterface):
    trust = "trusted"
    @op(description="同步订单")
    def push_order(self, order_id: str) -> dict: ...

@mini.agent_interface
class VendorAgent(AgentInterface):
    trust = "counterparty"
    @skill
    def confirm_eta(self, order_id: str) -> dict:
        """确认交期"""
        ...

def build_runtime() -> OntologyRuntime:
    # Intentionally missing db_url parameter AND missing all bindings!
    return OntologyRuntime(mini)
'''


def _probe_f1_sync_partial_dirty_batch() -> tuple[bool, str, dict[str, Any]]:
    """Test BidirectionalSyncAdapter with 2 valid rows + 1 invalid row triggering InvariantError."""
    onto = Ontology("sync_dirty_probe")

    @onto.entity
    class Cust(Entity):
        cust_id: str = field(primary_key=True)
        name: str
        credit: float = 0.0
        ai_score: float = 0.88  # Brain-only field that legacy sync must NEVER clobber

    @onto.action(roles=("admin",))
    def upsert_cust(tx: TxContext, cust_id: str, name: str, credit: float) -> str:
        if credit < 0:
            raise InvariantError("信用额度不能为负数", code="NEGATIVE_CREDIT")
        existing = tx.get(Cust, cust_id)
        if existing is None:
            tx.add(Cust(cust_id=cust_id, name=name, credit=credit))
        else:
            existing.name = name
            existing.credit = credit
        return cust_id

    @onto.action(roles=("admin",))
    def set_ai_score(tx: TxContext, cust_id: str, score: float) -> str:
        c = tx.require(Cust, cust_id)
        c.ai_score = score
        return cust_id

    rt = OntologyRuntime(onto)
    try:
        # Pre-seed C1 with brain-only ai_score=0.95
        sdk = rt.osdk(Actor(actor_id="seed", role="admin"))
        sdk.actions.invoke("upsert_cust", cust_id="C1", name="旧名称", credit=1000.0)
        sdk.actions.invoke("set_ai_score", cust_id="C1", score=0.95)

        ext_db: dict[str, dict[str, Any]] = {}
        adapter = BidirectionalSyncAdapter(
            service_name="LegacyCRM",
            id_prefix="C",
            ext_to_onto_transform=lambda r: {"cust_id": r["id"], "name": r["title"], "credit": r["limit"]},
            onto_to_ext_transform=lambda d: {"id": d["cust_id"], "title": d["name"], "limit": d["credit"]},
            read_external=lambda eid: ext_db.get(eid),
            write_external=lambda eid, payload: ext_db.__setitem__(eid, dict(payload)),
            uplink_action="upsert_cust",
            pk_param_name="cust_id",
            actor=Actor(actor_id="sync:crm", role="admin"),
        )
        rows = [
            {"id": "C1", "title": "华润新名称", "limit": 2000.0},
            {"id": "C_BAD", "title": "脏数据客户", "limit": -500.0},
            {"id": "C2", "title": "永辉采购", "limit": 3000.0},
        ]
        try:
            res = adapter.sync_from_external(rt, rows, external_id_field="id")
            c1_after = sdk.objects(Cust).where(cust_id="C1").first()
            c2_after = sdk.objects(Cust).where(cust_id="C2").first()
            ai_preserved = c1_after is not None and abs(float(c1_after.to_dict()["ai_score"]) - 0.95) < 1e-6
            c2_synced = c2_after is not None
            errors_list = getattr(res, "errors", None) or getattr(res, "failed_rows", None)
            partial_ok = ai_preserved and c2_synced and bool(errors_list)
            return (
                partial_ok,
                f"partial_res={res}, ai_preserved={ai_preserved}, c2_synced={c2_synced}",
                {"res": str(res), "ai_preserved": ai_preserved, "c2_synced": c2_synced},
            )
        except Exception as exc:
            c1_after = sdk.objects(Cust).where(cust_id="C1").first()
            c2_after = sdk.objects(Cust).where(cust_id="C2").first()
            return (
                False,
                f"Batch crashed on single dirty row ({type(exc).__name__}: {exc}); C2_after={c2_after is not None} (no dead-letter / partial isolation)",
                {
                    "exception": f"{type(exc).__name__}: {exc}",
                    "c1_updated": c1_after.to_dict() if c1_after else None,
                    "c2_synced": c2_after is not None,
                },
            )
    finally:
        rt.close()


def _probe_f2_post_commit_adapter_failure() -> tuple[bool, str, dict[str, Any]]:
    """Test what happens when a bound external Adapter raises a transient 503 network error during Post-Commit push."""
    onto = Ontology("push_resilience_probe")

    @onto.entity
    class Ticket(Entity):
        ticket_id: str = field(primary_key=True)
        status: str = "open"

    @onto.service_interface
    class FlakyWebhook(ServiceInterface):
        trust = "trusted"
        @op(description="推送通知")
        def notify(self, ticket_id: str) -> dict: ...

    @onto.action(roles=("admin",))
    def create_and_push(tx: TxContext, ticket_id: str) -> str:
        tx.add(Ticket(ticket_id=ticket_id, status="dispatched"))
        tx.add(
            WorkItem(
                item_id=f"WI-{ticket_id}",
                from_role="admin",
                to_target="FlakyWebhook",
                operation="notify",
                summary=f"通知 {ticket_id}",
                payload={"ticket_id": ticket_id},
            )
        )
        return ticket_id

    class _FlakyService:
        def notify(self, ticket_id: str) -> dict:
            raise ConnectionError("503 upstream webhook timeout")

        def handle_work_item(self, item: Any, runtime: Any) -> Any:
            raise ConnectionError("503 upstream webhook timeout")

    rt = OntologyRuntime(onto)
    try:
        rt.bind("FlakyWebhook", _FlakyService())
        sdk = rt.osdk(Actor(actor_id="u1", role="admin"))
        try:
            res = sdk.actions.invoke("create_and_push", ticket_id="TK-503")
            ticket = sdk.objects(Ticket).where(ticket_id="TK-503").first()
            dlog = list(rt.dispatch_log)
            has_failure_status = any(
                "error" in str(d).lower() or "fail" in str(d).lower() or d.get("status") == "failed"
                for d in dlog
            )
            ok = ticket is not None and has_failure_status
            return (
                ok,
                f"brain_committed={ticket is not None}, dispatch_log={dlog}",
                {"return_value": res.return_value, "brain_committed": ticket is not None, "dispatch_log": dlog},
            )
        except Exception as exc:
            ticket = sdk.objects(Ticket).where(ticket_id="TK-503").first()
            return (
                False,
                f"Action invoke raised unhandled {type(exc).__name__}: {exc} (brain_committed={ticket is not None}, dispatch_log={rt.dispatch_log})",
                {
                    "exception": f"{type(exc).__name__}: {exc}",
                    "brain_committed": ticket is not None,
                    "dispatch_log": list(rt.dispatch_log),
                },
            )
    finally:
        rt.close()


def _probe_f4_gateway_isolation_and_ledger_masking() -> tuple[bool, bool, dict[str, Any]]:
    """Test RuntimeGateway public/private isolation and whether inspect_ledger redacts masked fields."""
    onto = Ontology("gateway_security_probe")

    @onto.entity
    class Account(Entity):
        acct_id: str = field(primary_key=True)
        owner: str
        secret_pin: str = field(default="", masked=True)
        tenant: str = field(default="T1", rls_tag=True)

    @onto.service
    class PublicPortal(Service):
        public = True

        @op(readonly=True, description="公开健康检查")
        def ping(self) -> dict:
            return {"ok": True}

        @op(roles=("__public__", "admin"), description="创建脱敏测试账户")
        def open_account(self, tx: TxContext, acct_id: str, owner: str, secret_pin: str) -> str:
            tx.add(Account(acct_id=acct_id, owner=owner, secret_pin=secret_pin, tenant="T1"))
            return acct_id

    @onto.service
    class PrivateTreasury(Service):
        public = False

        @op(readonly=True, description="内部资金汇总（严禁对外暴露）")
        def total_cash(self) -> dict:
            return {"cash": 9999999}

    rt = OntologyRuntime(onto)
    try:
        gw = RuntimeGateway(rt, resolve_actor=lambda _ctx: Actor(actor_id="ext:1", role="__public__", rls_tags={"tenant": "T1"}))
        pub_res = gw.invoke_service("PublicPortal", "ping")
        priv_blocked = False
        priv_err = ""
        try:
            gw.invoke_service("PrivateTreasury", "total_cash")
        except Exception as exc:
            priv_blocked = True
            priv_err = f"{type(exc).__name__}: {exc}"

        # Write a masked secret_pin via governed action, then inspect raw runtime ledger vs FDE inspect_ledger
        gw.invoke_service("PublicPortal", "open_account", acct_id="A-1", owner="张三", secret_pin="TOPSECRET_9999")
        raw_ledger = rt.ledger(limit=10)
        ledger_json = json.dumps(raw_ledger, ensure_ascii=False, default=str)
        secret_leaked_in_ledger = "TOPSECRET_9999" in ledger_json

        return (
            bool(pub_res.result.get("ok")) and priv_blocked,
            not secret_leaked_in_ledger,
            {
                "public_ping": pub_res.result,
                "private_blocked": priv_blocked,
                "private_err": priv_err,
                "secret_leaked_in_ledger": secret_leaked_in_ledger,
                "ledger_sample_count": len(raw_ledger),
            },
        )
    finally:
        rt.close()


def run_fde_evaluator() -> dict[str, Any]:
    """Execute the 5-case PSM Runtime + FDE integration capability pressure test."""
    srv = create_fde_mcp_server()
    checks: list[dict[str, Any]] = []
    evidence: dict[str, Any] = {}

    def record(name: str, passed: bool, detail: str, severity: str = "P1") -> None:
        checks.append({"name": name, "passed": bool(passed), "severity": severity, "detail": detail})

    # ---- Case F1A: Real retail_o2c BidirectionalSyncAdapter via FDE MCP ----
    f1_sync = srv.call_tool(
        "verify_sync_adapter",
        {
            "runtime_module": "examples.retail_o2c.runtime.retail_runtime",
            "service_name": "LegacyCrmService",
            "external_id_field": "acct_id",
            "sample_rows": [
                {"acct_id": "901", "company_name": "华润测试", "phone_num": "138-0000-1111", "tier_code": 1, "initial_credit": 80000.0},
                {"acct_id": "902", "company_name": "永辉测试", "phone_num": "139-0000-2222", "tier_code": 2, "initial_credit": 50000.0},
            ],
        },
    )
    # Also test partial dirty batch resilience directly
    f1_dirty_ok, f1_dirty_detail, f1_dirty_ev = _probe_f1_sync_partial_dirty_batch()
    record(
        "f1_sync_adapter_idempotent_and_echo_suppression",
        bool(f1_sync.get("ok")) and bool((f1_sync.get("data") or {}).get("passed")),
        f"verify_sync_adapter={f1_sync.get('data') or f1_sync.get('message')}",
        "P0",
    )
    record(
        "f1_sync_adapter_dirty_row_partial_isolation_and_dead_letter",
        f1_dirty_ok,
        f1_dirty_detail,
        "P1",
    )
    evidence["case_f1_sync"] = {"fde_verify_sync_adapter": f1_sync, "dirty_batch_probe": f1_dirty_ev}

    # ---- Case F2: Post-Commit Auto-Push + Rollback Zero-Leak + Upstream 503 Resilience ----
    f2_push = srv.call_tool(
        "verify_push_flow",
        {
            "runtime_module": "examples.facility.runtime.facility_runtime",
            "steps": [
                {
                    "actor_id": "disp:1",
                    "role": "DispatcherRole",
                    "action": "register_asset_unit",
                    "params": {"unit_code": "A-101", "building": "A栋", "tenant_name": "星辰咖啡"},
                },
                {
                    "actor_id": "disp:1",
                    "role": "DispatcherRole",
                    "action": "create_repair_ticket",
                    "params": {"ticket_id": "T-1", "unit_id": "A-101", "description": "空调漏水", "priority": "urgent"},
                },
                {
                    "actor_id": "disp:1",
                    "role": "DispatcherRole",
                    "action": "RepairTicket.dispatch",
                    "params": {"ticket_id": "T-1", "technician_name": "王师傅"},
                },
            ],
        },
    )
    f2_push_data = f2_push.get("data") or {}
    f2_dispatched = f2_push_data.get("dispatch_log") or []
    record(
        "f2_post_commit_auto_push_zero_polling",
        bool(f2_push.get("ok")) and len(f2_dispatched) >= 1,
        f"dispatch_count={len(f2_dispatched)}, outcomes_ok={all(o.get('ok') for o in f2_push_data.get('outcomes', []))}",
        "P0",
    )

    f2_resil_ok, f2_resil_detail, f2_resil_ev = _probe_f2_post_commit_adapter_failure()
    record(
        "f2_post_commit_upstream_503_graceful_degradation_and_retry_log",
        f2_resil_ok,
        f2_resil_detail,
        "P1",
    )
    evidence["case_f2_push_and_resilience"] = {
        "fde_verify_push_flow": f2_push_data,
        "upstream_503_probe": f2_resil_ev,
    }

    # ---- Case F3: Sandbox Circuit-Breaker + Virtual Clock SLA Advancement (with Fail-Fast check) ----
    f3_clock = srv.call_tool(
        "verify_push_flow",
        {
            "runtime_module": "examples.retail_o2c.runtime.retail_runtime",
            "steps": [
                {
                    "actor_id": "mgr:1",
                    "role": "RetailStoreManager",
                    "rls_tags": {"org": "HQ"},
                    "action": "open_retail_store",
                    "params": {"store_id": "ST-SLA", "name": "时钟测试门店", "org": "HQ"},
                },
            ],
            "advance_clock_seconds": 3600 * 24 * 2,
        },
    )
    f3_failfast = srv.call_tool(
        "verify_push_flow",
        {
            "runtime_module": "examples.retail_o2c.runtime.retail_runtime",
            "steps": [
                {
                    "actor_id": "mgr:1",
                    "role": "SalesManager",
                    "rls_tags": {"org": "HQ"},
                    "action": "nonexistent_action",
                    "params": {},
                },
            ],
            "advance_clock_seconds": 3600 * 24 * 5,
        },
    )
    # Sandbox isolation test on facility runtime
    from examples.facility.runtime.facility_runtime import build_runtime as build_facility_rt

    sb_rt = build_facility_rt()
    try:
        sb_rt.enable_sandbox_isolation(allow_readonly=True)
        sdk = sb_rt.osdk(Actor(actor_id="disp:sb", role="DispatcherRole"))
        sdk.actions.invoke("register_asset_unit", unit_code="A-101", building="A栋", tenant_name="星辰咖啡")
        sdk.actions.invoke("create_repair_ticket", ticket_id="T-SB", unit_id="A-101", description="漏水", priority="urgent")
        sdk.actions.invoke("RepairTicket.dispatch", ticket_id="T-SB", technician_name="王师傅")
        sb_intercepts = list(sb_rt.sandbox_intercepted_calls)
    finally:
        sb_rt.close()
    f3_data = f3_clock.get("data") or {}
    f3_ff_data = f3_failfast.get("data") or {}
    f3_fired = f3_data.get("clock_fired") or []
    clock_ok = (
        bool(f3_clock.get("ok"))
        and bool(f3_data.get("passed"))
        and all("virtual_time" in cf for cf in f3_fired)
        and f3_ff_data.get("passed") is False
        and len(f3_ff_data.get("clock_fired") or []) == 0
    )
    record(
        "f3_sandbox_circuit_breaker_and_clock_advancement",
        len(sb_intercepts) >= 1 and clock_ok,
        f"sandbox_intercepts={len(sb_intercepts)}, clock_ok={clock_ok}, fired={len(f3_fired)}, failfast_fired={len(f3_ff_data.get('clock_fired') or [])}",
        "P0",
    )
    evidence["case_f3_sandbox_and_clock"] = {
        "sandbox_intercepts": sb_intercepts,
        "fde_clock_flow": f3_data,
        "fde_failfast_probe": f3_ff_data,
    }

    # ---- Case F4: RuntimeGateway Boundary Isolation & Audit Ledger Masking ----
    gw_ok, ledger_masked_ok, f4_ev = _probe_f4_gateway_isolation_and_ledger_masking()
    record(
        "f4_runtime_gateway_blocks_private_service",
        gw_ok,
        f"public_ping={f4_ev.get('public_ping')}, private_blocked={f4_ev.get('private_blocked')} ({f4_ev.get('private_err')})",
        "P0",
    )
    record(
        "f4_ledger_redacts_masked_fields_by_default",
        ledger_masked_ok,
        f"secret_leaked_in_ledger={f4_ev.get('secret_leaked_in_ledger')}",
        "P1",
    )
    evidence["case_f4_gateway_and_ledger"] = f4_ev

    # ---- Case F5: Incomplete Wiring Detection & Persistence Compatibility Gate ----
    with tempfile.TemporaryDirectory(prefix="oo_eval_fde_") as tmp:
        inc_file = Path(tmp) / "incomplete_runtime.py"
        inc_file.write_text(_INCOMPLETE_RUNTIME_CODE, encoding="utf-8")
        f5_unbound = srv.call_tool("list_unbound_targets", {"runtime_module": str(inc_file)})
        f5_verify = srv.call_tool("verify_wiring", {"runtime_module": str(inc_file)})
        f5_u_data = f5_unbound.get("data") or {}
        f5_v_data = f5_verify.get("data") or {}
        wiring_rejected = (f5_verify.get("ok") is False) or (f5_v_data.get("ok") is False)
        persistence_flagged = (
            f5_u_data.get("m0_persistence_compatible") is False
            and "db_url" in str(f5_verify.get("message") or "")
        )
        record(
            "f5_fde_detects_missing_bindings_and_missing_db_url_persistence",
            f5_u_data.get("unbound_count", 0) >= 3 and wiring_rejected and persistence_flagged,
            f"unbound_count={f5_u_data.get('unbound_count')}, wiring_ok={f5_verify.get('ok')}, persistence_flagged={persistence_flagged}",
            "P0",
        )
        evidence["case_f5_incomplete_wiring"] = {"list_unbound_targets": f5_u_data, "verify_wiring": f5_verify}

    passed_count = sum(1 for c in checks if c["passed"])
    failed_p0 = [c for c in checks if not c["passed"] and c["severity"] == "P0"]
    failed_p1 = [c for c in checks if not c["passed"] and c["severity"] == "P1"]
    return {
        "evaluator": "fde_evaluator",
        "title": "3 号：FDE 集成能力 Evaluator（PSM 运行态 + FDE 工具链压测）",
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
    report = run_fde_evaluator()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
