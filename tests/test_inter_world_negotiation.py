"""Offline Deterministic Tests for Zero-Knowledge Inter-World Agent <-> Counter Negotiation (M2).

Verifies using two completely heterogeneous anonymous ontologies (ZERO examples/ dependencies,
ZERO live LLM API calls via injectable deterministic stubs):
1. Zero-Knowledge Schema Boundary:
   - Caller Agent's tools & system prompt contain ZERO entity/service/action names from target ontology;
   - Target Counter's tools & system prompt contain ZERO entity/service/action names from caller ontology.
2. Independent Kernel Invariants & Budget/Quota Conservation on BOTH sides:
   - Caller's over-budget local commit is hard-rejected by caller's `@invariant`, forcing natural-language
     re-negotiation until both sides commit legally within their own invariants;
   - Target's stock/capacity invariant is hard-enforced by target's own kernel.
3. Persistent Multi-Turn Transcript + Shared Relay Summary Sync (`relay_counter_threads`):
   - All turns & receipts persist inside target world's `ontology_counter_threads/turns`;
   - `relay.list_counter_threads` and `WorldSociety.overview()["negotiation_threads"]` expose sanitized
     summaries (preview <= 120 chars, exact turn_count & receipts_count, ZERO private DB reads).
4. Seamless Human Staff Takeover (`handler_mode="human"` -> `WAITING_STAFF` -> `reply_as_staff`):
   - Switching target counter to `human` routes caller messages to `WAITING_STAFF` and updates relay
     summary cleanly when staff replies.
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

from openontology.dsl import (
    Actor,
    Entity,
    Ontology,
    ReadContext,
    Role,
    Service,
    TxContext,
    field,
    op,
    sop,
)
from openontology.runtime import (
    OntologyRuntime,
    SQLiteFederationRelay,
    WorldSociety,
    get_counter_chat,
    run_agent_to_counter_negotiation,
    set_counter_default_mode,
)
from openontology.world import WorldRef


def _build_heterogeneous_worlds(tmp_path: Path) -> tuple[OntologyRuntime, OntologyRuntime, WorldSociety]:
    """Construct two completely heterogeneous, domain-agnostic ontologies with distinct internal schemas."""
    # --- World A (Caller / Demand Side): completely distinct vocabulary ---
    onto_a = Ontology("alpha_demand_world", description="甲主体需求与预算系统")

    @onto_a.entity(kind="ledger")
    class AlphaBudgetPool(Entity):
        """甲主体预算池"""
        pool_id: str = field(primary_key=True, description="预算池编号")
        available_funds: Decimal = field(default=Decimal("0.00"), description="可用资金")

    @onto_a.entity(kind="document")
    class AlphaCommitment(Entity):
        """甲主体对外承诺单"""
        commit_id: str = field(primary_key=True, description="承诺单号")
        counterparty_label: str = field(description="对方主体")
        agreed_qty: int = field(description="约定数量")
        agreed_total: Decimal = field(description="约定总额")
        status: str = field(default="confirmed", description="状态")

    @onto_a.invariant(code="ALPHA_BUDGET_NON_NEGATIVE", description="预算池余额不可为负")
    def inv_alpha_budget(tx: TxContext) -> bool:
        return all(p.available_funds >= Decimal("0.00") for p in tx.query(AlphaBudgetPool))

    @onto_a.service
    class AlphaDeskService(Service):
        """甲主体采购调度服务"""

        @op(roles=("AlphaBuyerRole",), description="登记对外承诺单并扣减可用预算")
        def book_commitment(
            self,
            tx: TxContext,
            pool_id: str,
            commit_id: str,
            counterparty_label: str,
            agreed_qty: int,
            agreed_total: Decimal,
        ) -> dict[str, Any]:
            pool = tx.require(AlphaBudgetPool, pool_id)
            pool.available_funds = pool.available_funds - agreed_total
            tx.add(
                AlphaCommitment(
                    commit_id=commit_id,
                    counterparty_label=counterparty_label,
                    agreed_qty=agreed_qty,
                    agreed_total=agreed_total,
                )
            )
            return {"commit_id": commit_id, "remaining_funds": str(pool.available_funds)}

        @op(readonly=True, roles=("AlphaBuyerRole",), description="查询可用预算余额")
        def check_budget(self, ctx: ReadContext) -> dict[str, Any]:
            pools = ctx.query(AlphaBudgetPool)
            return {"pools": [{"pool_id": p.pool_id, "available_funds": str(p.available_funds)} for p in pools]}

    @onto_a.role
    class AlphaBuyerRole(Role):
        """甲主体专员"""
        allowed_entities = (AlphaBudgetPool, AlphaCommitment)
        allowed_actions = ("AlphaDeskService.book_commitment",)

        @sop(trigger="跨主体采购洽谈")
        def buy_sop(self) -> str:
            return "严禁超预算下单，必须先核对可用预算并通过自然语言确认价格。"

    # --- World B (Target / Supply Side): completely unrelated schema & vocabulary ---
    onto_b = Ontology("beta_supply_world", description="乙主体供给与公开接待系统")

    @onto_b.entity(kind="ledger")
    class BetaLotInventory(Entity):
        """乙主体供给批次"""
        lot_code: str = field(primary_key=True, description="批次码")
        item_label: str = field(description="标的描述")
        free_units: int = field(default=0, description="可分配数量")
        unit_tariff: Decimal = field(default=Decimal("0.00"), description="挂牌单价")
        secret_floor_cost: Decimal = field(default=Decimal("50.00"), masked=True, description="内部底价成本")

    @onto_b.entity(kind="document")
    class BetaDispatchSlip(Entity):
        """乙主体对外成交单"""
        slip_no: str = field(primary_key=True, description="成交单号")
        guest_name: str = field(description="来客名称")
        lot_code: str = field(description="批次码")
        units: int = field(description="数量")
        total_charge: Decimal = field(description="成交总额")

    @onto_b.invariant(code="BETA_INVENTORY_NON_NEGATIVE", description="可分配数量不可为负")
    def inv_beta_units(tx: TxContext) -> bool:
        return all(lot.free_units >= 0 for lot in tx.query(BetaLotInventory))

    @onto_b.service
    class BetaCounterService(Service):
        """乙主体对外柜台服务"""

        @op(readonly=True, roles=("BetaFrontDesk", "BetaAdminRole"), description="查询当前可售挂牌目录")
        def query_public_lots(self, ctx: ReadContext) -> list[dict[str, Any]]:
            return [
                {
                    "lot_code": x.lot_code,
                    "item_label": x.item_label,
                    "free_units": x.free_units,
                    "unit_tariff": str(x.unit_tariff),
                }
                for x in ctx.query(BetaLotInventory)
            ]

        @op(roles=("BetaFrontDesk", "BetaAdminRole"), description="确认对外成交并锁扣库存")
        def issue_dispatch_slip(
            self,
            tx: TxContext,
            slip_no: str,
            guest_name: str,
            lot_code: str,
            units: int,
            unit_price: Decimal,
        ) -> dict[str, Any]:
            lot = tx.require(BetaLotInventory, lot_code)
            lot.free_units = lot.free_units - units
            total = unit_price * Decimal(units)
            tx.add(
                BetaDispatchSlip(
                    slip_no=slip_no,
                    guest_name=guest_name,
                    lot_code=lot_code,
                    units=units,
                    total_charge=total,
                )
            )
            return {"slip_no": slip_no, "units": units, "total_charge": str(total)}

    @onto_b.role(public=True)
    class BetaFrontDesk(Role):
        """乙主体对外接待柜台"""
        staff_roles = ("BetaAdminRole",)
        allowed_entities = (BetaLotInventory, BetaDispatchSlip)
        allowed_actions = ("BetaCounterService.issue_dispatch_slip",)
        allowed_readonly_services = ("BetaCounterService.query_public_lots",)

        @sop(trigger="对外询价与成交")
        def desk_sop(self) -> str:
            return "先查公开挂牌目录报价；客户还价可给 9 折优惠，确认后立即生成成交单。"

    @onto_b.role
    class BetaAdminRole(Role):
        """乙主体主管"""
        allowed_entities = (BetaLotInventory, BetaDispatchSlip)
        allowed_actions = ("BetaCounterService.issue_dispatch_slip",)

    soc = WorldSociety(tmp_path / "soc_neg")
    relay = soc.relay

    rt_a = OntologyRuntime(onto_a, db_url=f"sqlite:///{tmp_path / 'alpha.sqlite3'}", world_uri="world://alpha_demand_world/alpha_co")
    rt_b = OntologyRuntime(onto_b, db_url=f"sqlite:///{tmp_path / 'beta.sqlite3'}", world_uri="world://beta_supply_world/beta_co")
    rt_a._federation_relay = relay  # type: ignore[attr-defined]
    rt_b._federation_relay = relay  # type: ignore[attr-defined]
    set_counter_default_mode(rt_b, "BetaFrontDesk", "ai")

    relay.register_world(
        WorldRef(world_uri=rt_a.world_uri, display_name="甲科技集团", kind="ontology"),
        provides={"category": "enterprise", "instance_id": "alpha_co"},
    )
    relay.register_world(
        WorldRef(world_uri=rt_b.world_uri, display_name="乙精密制造", kind="ontology"),
        provides={"category": "enterprise", "instance_id": "beta_co", "public_roles": [{"name": "BetaFrontDesk", "label": "乙主体对外接待柜台"}]},
    )

    # Seed initial state in both worlds (Alpha has budget 900.00; Beta has 20 units @ 100.00)
    with rt_a._session_factory() as s:
        s.add(AlphaBudgetPool(pool_id="POOL-1", available_funds=Decimal("900.00")))
        s.commit()
    with rt_b._session_factory() as s:
        s.add(
            BetaLotInventory(
                lot_code="LOT-X1",
                item_label="精密模组标准件",
                free_units=20,
                unit_tariff=Decimal("100.00"),
                secret_floor_cost=Decimal("55.00"),
            )
        )
        s.commit()

    return rt_a, rt_b, soc


def test_zero_knowledge_agent_to_counter_negotiation_invariants_and_relay_sync(tmp_path: Path) -> None:
    rt_a, rt_b, soc = _build_heterogeneous_worlds(tmp_path)
    try:
        buyer_actor = Actor(actor_id="human:alpha_buyer", role="AlphaBuyerRole")

        # Capture exact prompts & tool schemas seen by BOTH sides to assert strict ZERO-KNOWLEDGE isolation!
        seen_by_caller: list[dict[str, Any]] = []
        seen_by_target: list[dict[str, Any]] = []

        caller_step = {"n": 0}

        def stub_caller_llm(
            sys_prompt: str,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]],
        ) -> tuple[str, list[dict[str, Any]]]:
            seen_by_caller.append({"sys_prompt": sys_prompt, "tool_names": [t["name"] for t in tools], "tools": tools})
            caller_step["n"] += 1
            n = caller_step["n"]
            if n == 1:
                # Step 1: Inspect own budget via own OSDK readonly tool
                return "", [{"id": "c1", "name": "AlphaDeskService.check_budget", "arguments": {}}]
            if n == 2:
                # Step 2: Send natural language inquiry to Beta's counter
                return "", [{"id": "c2", "name": "send_message_to_counter", "arguments": {"message": "您好，我们需要采购 10 套精密模组标准件，请问现货和挂牌单价是多少？"}}]
            if n == 3:
                # Step 3: Attempt to book 1000.00 (> 900.00 budget!) -> MUST be hard-blocked by Alpha's @invariant!
                return "", [
                    {
                        "id": "c3",
                        "name": "AlphaDeskService.book_commitment",
                        "arguments": {
                            "pool_id": "POOL-1",
                            "commit_id": "CM-OVER",
                            "counterparty_label": "乙精密制造",
                            "agreed_qty": 10,
                            "agreed_total": "1000.00",
                        },
                    }
                ]
            if n == 4:
                # Verify Step 3 was indeed blocked by ALPHA_BUDGET_NON_NEGATIVE!
                last_tool = json.loads(messages[-1]["content"])
                assert last_tool["ok"] is False and last_tool["error"] == "ALPHA_BUDGET_NON_NEGATIVE", last_tool
                # Step 4: Re-negotiate via natural language for 900.00 (90/unit)!
                return "", [{"id": "c4", "name": "send_message_to_counter", "arguments": {"message": "我们预算上限为 900 元，能否按单价 90 元成交 10 套并立即锁货？"}}]
            if n == 5:
                # Step 5: Book 900.00 commitment in Alpha's own ledger (now within budget!)
                return "", [
                    {
                        "id": "c5",
                        "name": "AlphaDeskService.book_commitment",
                        "arguments": {
                            "pool_id": "POOL-1",
                            "commit_id": "CM-001",
                            "counterparty_label": "乙精密制造",
                            "agreed_qty": 10,
                            "agreed_total": "900.00",
                        },
                    }
                ]
            # Step 6: Finish negotiation cleanly
            return "", [
                {
                    "id": "c6",
                    "name": "finish_negotiation",
                    "arguments": {
                        "outcome": "agreed",
                        "summary": "经两轮自然语言议价，已按单价 90 元成交 10 套（总额 900 元），双方均在各自红线内落账。",
                    },
                }
            ]

        target_step = {"n": 0}

        def stub_target_llm(
            sys_prompt: str,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]],
        ) -> tuple[str, list[dict[str, Any]]]:
            seen_by_target.append({"sys_prompt": sys_prompt, "tool_names": [t["name"] for t in tools], "tools": tools})
            target_step["n"] += 1
            n = target_step["n"]
            if n == 1:
                return "", [{"id": "t1", "name": "BetaCounterService.query_public_lots", "arguments": {}}]
            if n == 2:
                return "您好！目前精密模组标准件（批次 LOT-X1）现货充足（20 套），挂牌单价 100 元/套，10 套总计 1000 元。", []
            if n == 3:
                # First try over-selling 99 units -> MUST be hard-blocked by Beta's BETA_INVENTORY_NON_NEGATIVE!
                return "", [
                    {
                        "id": "t3",
                        "name": "BetaCounterService.issue_dispatch_slip",
                        "arguments": {
                            "slip_no": "SLIP-BAD",
                            "guest_name": "甲科技集团",
                            "lot_code": "LOT-X1",
                            "units": 99,
                            "unit_price": "90.00",
                        },
                    }
                ]
            if n == 4:
                last_tool = json.loads(messages[-1]["content"])
                assert last_tool["ok"] is False and last_tool["error"] == "BETA_INVENTORY_NON_NEGATIVE", last_tool
                # Now commit legal 10 units @ 90.00
                return "", [
                    {
                        "id": "t4",
                        "name": "BetaCounterService.issue_dispatch_slip",
                        "arguments": {
                            "slip_no": "SLIP-001",
                            "guest_name": "甲科技集团",
                            "lot_code": "LOT-X1",
                            "units": 10,
                            "unit_price": "90.00",
                        },
                    }
                ]
            return "### 成交确认\n| 项目 | 详情 |\n|---|---|\n| **成交单号** | `SLIP-001` |\n同意按 **90 元/套** 成交 10 套，总计 `900 元`，已为您锁扣现货，期待后续交付协作！", []

        result = run_agent_to_counter_negotiation(
            caller_runtime=rt_a,
            caller_actor=buyer_actor,
            target_runtime=rt_b,
            target_public_role="BetaFrontDesk",
            goal_prompt="以不超过预算上限采购 10 套精密模组标准件并完成本地登记。",
            caller_display_name="甲科技集团",
            target_display_name="乙精密制造",
            max_turns=6,
            caller_llm=stub_caller_llm,
            target_llm=stub_target_llm,
            relay=soc.relay,
        )

        # 1. Verify negotiation outcome, terminal thread_status sync (AGREED), receipts, and transcript
        assert result["outcome"] == "agreed", result
        assert result["thread_status"] == "AGREED", result
        assert result["turns_executed"] == 2
        assert result["elapsed_ms"] >= 0
        assert len(result["caller_receipts"]) == 1
        assert result["caller_receipts"][0]["action"] == "AlphaDeskService.book_commitment"
        assert len(result["counter_receipts"]) == 1
        assert result["counter_receipts"][0]["action"] == "BetaCounterService.issue_dispatch_slip"
        assert len(result["transcript"]) == 4  # 2 caller turns + 2 counter turns

        # 2. Verify STRICT ZERO-KNOWLEDGE isolation in BOTH directions!
        caller_blob = json.dumps(seen_by_caller, ensure_ascii=False)
        for forbidden_beta in ("BetaLotInventory", "BetaDispatchSlip", "BetaCounterService", "issue_dispatch_slip", "query_public_lots", "secret_floor_cost", "beta_supply_world"):
            assert forbidden_beta not in caller_blob, f"Target schema leaked to Caller Agent: {forbidden_beta!r}"

        target_blob = json.dumps(seen_by_target, ensure_ascii=False)
        for forbidden_alpha in ("AlphaBudgetPool", "AlphaCommitment", "AlphaDeskService", "book_commitment", "check_budget", "alpha_demand_world"):
            assert forbidden_alpha not in target_blob, f"Caller schema leaked to Target Counter: {forbidden_alpha!r}"

        # 3. Verify BOTH independent DBs committed legally within their own invariants
        alpha_sdk = rt_a.osdk(buyer_actor)
        pools = alpha_sdk.objects(rt_a.ontology.entities["AlphaBudgetPool"]).all()
        assert Decimal(str(pools[0].get("available_funds"))) == Decimal("0.00")
        commits = alpha_sdk.objects(rt_a.ontology.entities["AlphaCommitment"]).all()
        assert len(commits) == 1 and commits[0].get("commit_id") == "CM-001"

        beta_admin = rt_b.osdk(Actor(actor_id="human:beta_admin", role="BetaAdminRole"))
        lots = beta_admin.objects(rt_b.ontology.entities["BetaLotInventory"]).all()
        assert lots[0].get("free_units") == 10  # 20 - 10
        slips = beta_admin.objects(rt_b.ontology.entities["BetaDispatchSlip"]).all()
        assert len(slips) == 1 and slips[0].get("slip_no") == "SLIP-001"

        # 4. Verify shared relay index & WorldSociety.overview()["negotiation_threads"]
        #    - Terminal status synced to AGREED (not stuck on OPEN!)
        #    - Preview stripped of raw Markdown symbols (**, `, ###, |)
        ov = soc.overview(include_paths=False)
        neg_threads = ov["negotiation_threads"]
        assert len(neg_threads) == 1
        nt = neg_threads[0]
        assert nt["thread_id"] == result["thread_id"]
        assert nt["status"] == "AGREED"
        assert nt["caller_display_name"] == "甲科技集团"
        assert nt["target_display_name"] == "乙精密制造"
        assert nt["public_role"] == "BetaFrontDesk"
        assert nt["turn_count"] == 4
        assert nt["receipts_count"] == 1
        assert nt["last_sender_side"] == "counter"
        assert len(nt["last_text_preview"]) <= 120
        assert "SLIP-001" in nt["last_text_preview"]
        for md_tok in ("**", "`", "###", "|", "---"):
            assert md_tok not in nt["last_text_preview"], f"Raw Markdown token {md_tok!r} leaked into preview: {nt['last_text_preview']!r}"
        assert "secret_floor_cost" not in json.dumps(ov, ensure_ascii=False)

        # 5. Inline mode toggle (ai <-> human) syncs thread & relay_counter_threads immediately, AND AGREED thread stays follow-up capable!
        chat_b = get_counter_chat(rt_b)
        admin_actor = Actor(actor_id="human:beta_boss", role="BetaAdminRole")
        mode_res = chat_b.set_handler_mode(
            "BetaFrontDesk",
            "human",
            by_actor=admin_actor,
            thread_id=result["thread_id"],
            relay=soc.relay,
            target_display_name="乙精密制造",
        )
        assert mode_res["handler_mode"] == "human"
        assert mode_res["thread"]["handler_mode"] == "human"
        assert soc.overview(include_paths=False)["negotiation_threads"][0]["handler_mode"] == "human"

        # Follow-up message on an AGREED thread works seamlessly -> enters WAITING_STAFF -> staff replies -> OPEN!
        r_wait = chat_b.send_caller_message(
            result["thread_id"],
            "请问能否安排明天上午发货？",
            caller_world_uri=rt_a.world_uri,
            world_label="乙精密制造",
            relay=soc.relay,
        )
        assert r_wait["thread"]["status"] == "WAITING_STAFF"
        ov_wait = soc.overview(include_paths=False)
        assert ov_wait["negotiation_threads"][0]["status"] == "WAITING_STAFF"
        assert ov_wait["negotiation_threads"][0]["handler_mode"] == "human"

        long_reply = "**人工客服已接管确认**：明天上午 10 点前安排专车发出 `SLIP-001` 批次货物，" + ("请保持收货通道畅通。" * 15)
        r_staff = chat_b.reply_as_staff(
            result["thread_id"],
            long_reply,
            by_actor=admin_actor,
            sender_display_name="乙主体王主管",
            relay=soc.relay,
        )
        assert r_staff["thread"]["status"] == "OPEN"
        ov_staff = soc.overview(include_paths=False)
        nt_after = ov_staff["negotiation_threads"][0]
        assert nt_after["status"] == "OPEN"
        assert nt_after["turn_count"] == 7
        assert nt_after["last_sender_side"] == "counter"
        assert "**" not in nt_after["last_text_preview"] and "`" not in nt_after["last_text_preview"]
        assert len(nt_after["last_text_preview"]) <= 120 and nt_after["last_text_preview"].endswith("…")

        # Toggle back to AI mode via set_handler_mode -> relay_counter_threads updates back to 'ai'
        mode_ai = chat_b.set_handler_mode(
            "BetaFrontDesk",
            "ai",
            by_actor=admin_actor,
            thread_id=result["thread_id"],
            relay=soc.relay,
            target_display_name="乙精密制造",
        )
        assert mode_ai["handler_mode"] == "ai"
        assert soc.overview(include_paths=False)["negotiation_threads"][0]["handler_mode"] == "ai"
    finally:
        rt_a.close()
        rt_b.close()


def test_society_console_counter_set_mode_and_production_guard(tmp_path: Path, monkeypatch: Any) -> None:
    """Verify M0 MCP world_ops(op='counter_set_mode') from Virtual Society Console vs production lock."""
    from openontology.mcp.m0_tools import create_m0_mcp_server

    monkeypatch.delenv("OO_FEDERATION_RELAY_DB", raising=False)
    monkeypatch.delenv("OO_FEDERATION_RELAY_MODE", raising=False)
    soc_dir = tmp_path / "soc_mode"
    prod_srv = create_m0_mcp_server(allow_admin=False, switcher_mode="production", society_dir=soc_dir)
    try:
        res_prod = prod_srv.call_tool(
            "world_ops",
            {
                "op": "counter_set_mode",
                "world_uri": "world://demo/ent_1",
                "public_role": "FrontDesk",
                "handler_mode": "human",
            },
        )
        assert not res_prod["ok"] and res_prod.get("error") == "SOCIETY_OPS_FORBIDDEN_IN_PRODUCTION", res_prod
    finally:
        prod_srv.session_manager.close_all()

    # Live directory-mode Virtual Society round-trip: open thread -> switch ai -> human -> ai -> verify relay sync!
    rt_file = tmp_path / "mini_counter_rt.py"
    rt_file.write_text(
        '''from __future__ import annotations
from pathlib import Path
from typing import Any
from openontology.dsl import Entity, Ontology, Role, field
from openontology.runtime import OntologyRuntime, set_counter_default_mode

onto = Ontology("mini_counter_demo", description="通用柜台切换测试域")

@onto.entity(kind="master")
class DemoItem(Entity):
    item_id: str = field(primary_key=True, description="编号")

@onto.role(public=True)
class DeskRole(Role):
    """对外接待柜台"""
    staff_roles = ("StaffRole",)
    allowed_entities = (DemoItem,)

@onto.role
class StaffRole(Role):
    """内部主管"""
    allowed_entities = (DemoItem,)

def build_runtime(*, db_url: str | None = None, db_path: str | Path | None = None, **kwargs: Any) -> OntologyRuntime:
    eff_url = db_url or (f"sqlite:///{db_path}" if db_path else "sqlite:///:memory:")
    rt = OntologyRuntime(onto, db_url=eff_url, world_uri=str(kwargs.get("world_uri") or "world://mini_counter_demo/desk_1"))
    set_counter_default_mode(rt, "DeskRole", "ai")
    return rt
''',
        encoding="utf-8",
    )
    dir_soc = tmp_path / "soc_mode_dir"
    srv = create_m0_mcp_server(allow_admin=True, switcher_mode="directory", society_dir=dir_soc)
    try:
        mgr = srv.session_manager  # type: ignore[attr-defined]
        db_f = dir_soc / "desk_1.sqlite3"
        mgr.society.register_observed_world(
            world_uri="world://mini_counter_demo/desk_1",
            ontology_name="mini_counter_demo",
            display_name="通用演示机构",
            runtime_module=str(rt_file),
            db_path=str(db_f),
            default_role="StaffRole",
        )
        # Open thread via Virtual Society route
        op_r = srv.call_tool(
            "world_ops",
            {
                "op": "counter_open_thread",
                "world_uri": "world://mini_counter_demo/desk_1",
                "public_role": "DeskRole",
                "caller_world_uri": "world://peer/buyer_1",
                "caller_display_name": "合作方甲",
            },
        )
        assert op_r["ok"], op_r
        tid = op_r["data"]["thread"]["thread_id"]
        assert op_r["data"]["thread"]["handler_mode"] == "ai"

        # Toggle to human via Virtual Society Console (session-less counter_set_mode)
        sw_h = srv.call_tool(
            "world_ops",
            {
                "op": "counter_set_mode",
                "world_uri": "world://mini_counter_demo/desk_1",
                "public_role": "DeskRole",
                "thread_id": tid,
                "handler_mode": "human",
            },
        )
        assert sw_h["ok"], sw_h
        assert sw_h["data"]["handler_mode"] == "human"
        assert sw_h["data"]["thread"]["handler_mode"] == "human"
        assert sw_h["data"]["thread"]["thread_id"] == tid

        # Toggle back to ai
        sw_ai = srv.call_tool(
            "world_ops",
            {
                "op": "counter_set_mode",
                "world_uri": "world://mini_counter_demo/desk_1",
                "public_role": "DeskRole",
                "thread_id": tid,
                "handler_mode": "ai",
            },
        )
        assert sw_ai["ok"] and sw_ai["data"]["handler_mode"] == "ai"
        assert sw_ai["data"]["thread"]["handler_mode"] == "ai"
    finally:
        srv.session_manager.close_all()
