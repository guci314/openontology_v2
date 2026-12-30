"""极简咖啡店运行态装配 + RFC-0010 分形世界跨中继演示引擎（PSM 层）。

展示 OpenOntology v4 中「独立主权自然人本体（std_natural_person）」与「业务组织本体（mini_cafe）」
通过共享 ``SQLiteFederationRelay`` 完成的三接口正交组合：
1. 对外公开供给面（Provides）：``CafePublicService`` / ``CustomerSelfServiceRole`` 支持顾客自助查菜单、下单、查状态；
2. 最小权限双岗位（Inward）：``StoreManagerRole``（店长）与 ``BaristaRole``（咖啡师）严格分离；
3. 正交外部依赖（Requires）：
   - ``WorkerDirectoryInterface``：公开名录检索、``pending -> active`` 上岗握手与权威吊销表（CRL）撤权；
   - ``PayrollSettlementInterface``：严格三态发薪清算（``delivered`` 核销 / ``definite_reject`` 退回 / ``pending`` 或 ``unknown_outcome`` 保留在途）；
4. 打卡考勤与双世界资金守恒：未打卡禁止出杯 → 上班打卡 → 出杯/撤单 → 下班核算工时提成 → 跨世界发薪 0.00 误差守恒；
5. 主动辞职零窗口撤权：自然人侧 ``PersonEmploymentLink.resign`` 触发 CRL 同步撤权，旧句柄立即返回 ``ACTOR_DISABLED``。
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
import tempfile
from typing import Any

from openontology import Actor, PermissionDeniedError, make_world_uri
from openontology.runtime import (
    ActorDirectory,
    ActorRecord,
    OntologyRuntime,
    SQLiteFederationRelay,
    ServiceAdapter,
)
from openontology_stdlib.l1.natural_person import (
    NaturalPersonService,
    PersonBalanceSheet,
    PersonEmploymentLink,
)
from openontology_stdlib.natural_person_runtime import (
    EVENT_TOPIC_BINDING_REVOKED,
    build_runtime as build_natural_person_runtime,
    process_natural_person_relay_inbox,
    resolve_relay_path,
)

from examples.person_clockin_demo.domain import mini_cafe_domain as cafe_dom


def register_default_actors(runtime: OntologyRuntime) -> None:
    """为咖啡店工作台预置默认店长与默认当班咖啡师身份（自然人上岗时将动态注册 `person:<id>`）。"""
    admin = Actor(actor_id="system:bootstrap", role="admin")
    if runtime.actors.get("human:manager_default") is None:
        runtime.actors.register(
            display_name="默认店长",
            actor_id="human:manager_default",
            target_name="StoreManagerRole",
            target_kind="role",
            rls_tags={},
            by_actor=admin,
        )
    if runtime.actors.get("human:barista_default") is None:
        runtime.actors.register(
            display_name="默认当班咖啡师",
            actor_id="human:barista_default",
            target_name="BaristaRole",
            target_kind="role",
            rls_tags={},
            by_actor=admin,
        )


class _RelaySyncedActorDirectory:
    """Thin ActorDirectory proxy that consumes ``world.binding.revoked`` events before auth checks."""

    def __init__(self, inner: ActorDirectory, rt: OntologyRuntime, relay: SQLiteFederationRelay) -> None:
        self._inner = inner
        self._rt = rt
        self._relay = relay
        self._syncing = False

    def sync_revocations(self) -> int:
        if self._syncing:
            return 0
        self._syncing = True
        revoked_count = 0
        try:
            events = self._relay.poll_events(
                topic=EVENT_TOPIC_BINDING_REVOKED,
                consumer_world_uri=self._rt.world_uri,
            )
            if not events:
                return 0
            admin = Actor(actor_id="system:cafe_event_consumer", role="admin", unmasked=True)
            admin_sdk = self._rt.osdk(admin)
            for ev in events:
                payload = ev.payload or {}
                target_host = str(payload.get("host_world_uri") or "")
                emp_org = str(payload.get("employer_org") or "")
                if target_host:
                    if target_host != self._rt.world_uri:
                        continue
                elif emp_org:
                    accepted_orgs = {
                        self._rt.world_uri,
                        f"{self._rt.ontology.name}/{self._rt.world_ref.instance_id}",
                    }
                    if self._rt.world_ref.instance_id == "default":
                        accepted_orgs.add(self._rt.ontology.name)
                    if emp_org not in accepted_orgs:
                        continue
                bound_uri = str(payload.get("bound_world_uri") or "")
                pid = str(payload.get("person_id") or "")
                ev_mode = str(payload.get("mode") or "resigned")
                reason_by_mode = {
                    "resigned": "自然人已在个人世界主动辞职离岗",
                    "laid_off": "自然人世界管理员已办理停岗裁员",
                    "terminated": "自然人档案已注销归档或终止聘任",
                }
                zh_reason = reason_by_mode.get(ev_mode, "自然人侧已终止聘任关系")
                if bound_uri:
                    revoked = self._rt.world_bindings.revoke_by_bound_world(
                        bound_uri,
                        reason=zh_reason,
                        by_actor=admin,
                    )
                    for b in revoked:
                        self._relay.upsert_binding(b)
                    revoked_count += len(revoked)
                if pid:
                    act = self._inner.get(f"person:{pid}")
                    if act is not None and act.status == "active":
                        self._inner.disable(act.actor_id, by_actor=admin)
                        revoked_count += 1
                    for asgn in (
                        admin_sdk.objects(cafe_dom.BaristaAssignment)
                        .where(person_id=pid, status="ACTIVE")
                        .limit(10)
                        .all()
                    ):
                        # Local-only departure记账 — NEVER re-emits notify_binding_revoked back (RFC-0010 v2 P1-8 zero loop!)
                        admin_sdk.actions.invoke(
                            "CafeCounterService.record_voluntary_resignation",
                            assignment_id=asgn.assignment_id,
                            reason=zh_reason,
                        )
            return revoked_count
        finally:
            self._syncing = False

    def get(self, actor_id: str) -> ActorRecord | None:
        self.sync_revocations()
        return self._inner.get(actor_id)

    def find_by_name(self, display_name: str, *, target_name: str | None = None) -> list[ActorRecord]:
        self.sync_revocations()
        return self._inner.find_by_name(display_name, target_name=target_name)

    def find_by_external_identity(
        self,
        external_identity: str,
        *,
        target_name: str | None = None,
        include_disabled: bool = False,
    ) -> list[ActorRecord]:
        self.sync_revocations()
        return self._inner.find_by_external_identity(
            external_identity,
            target_name=target_name,
            include_disabled=include_disabled,
        )

    def list(self, **kwargs: Any) -> list[ActorRecord]:
        self.sync_revocations()
        return self._inner.list(**kwargs)

    def register(self, **kwargs: Any) -> ActorRecord:
        return self._inner.register(**kwargs)

    def update(self, actor_id: str, **kwargs: Any) -> ActorRecord:
        return self._inner.update(actor_id, **kwargs)

    def disable(self, actor_id: str, **kwargs: Any) -> ActorRecord:
        return self._inner.disable(actor_id, **kwargs)

    def enable(self, actor_id: str, **kwargs: Any) -> ActorRecord:
        return self._inner.enable(actor_id, **kwargs)


def _deliver_to_sibling_np_world(relay: SQLiteFederationRelay) -> None:
    """If a persisted std_natural_person world is registered on this relay, flush its inbound queue immediately."""
    np_worlds = relay.list_worlds(ontology_name="std_natural_person")
    # Prefer the non-pooled host world record so we preserve its exact instance_id/world_uri/display_name (no ghost default!)
    host_worlds = [
        w
        for w in np_worlds
        if not isinstance((w.get("provides") or {}).get("public_profile"), dict)
        and str(w.get("db_path") or "").startswith("sqlite:///")
        and ":memory:" not in str(w.get("db_path") or "")
    ]
    cands = host_worlds or [
        w
        for w in np_worlds
        if str(w.get("db_path") or "").startswith("sqlite:///") and ":memory:" not in str(w.get("db_path") or "")
    ]
    if not cands:
        return
    chosen = cands[0]
    db_url = str(chosen["db_path"])
    prov = chosen.get("provides") if isinstance(chosen.get("provides"), dict) else {}
    inst_id = str(prov.get("instance_id") or chosen.get("instance_id") or "default")
    is_pooled_row = isinstance(prov.get("public_profile"), dict)
    eff_inst = "default" if is_pooled_row else inst_id
    eff_uri = "" if is_pooled_row else str(chosen.get("world_uri") or "")
    eff_disp = "" if is_pooled_row else str(chosen.get("display_name") or "")
    np_rt = build_natural_person_runtime(
        db_url=db_url,
        relay_db_path=relay.db_path,
        instance_id=eff_inst,
        display_name=eff_disp,
        world_uri=eff_uri,
    )
    try:
        process_natural_person_relay_inbox(np_rt, relay)
    finally:
        np_rt.close()


def _resolve_employer_org(rt: OntologyRuntime, employer_org: str) -> str:
    """Resolve effective employer identifier, backfilling rt ontology/instance when omitted."""
    inst_id = str(rt.world_ref.instance_id or "default")
    raw = str(employer_org or "").strip()
    if inst_id != "default":
        return f"{rt.ontology.name}/{inst_id}"
    return raw or rt.ontology.name


def _resolve_employer_display_name(rt: OntologyRuntime, relay: SQLiteFederationRelay | None) -> str:
    """Resolve human-readable Chinese store name for cross-world hiring notices."""
    admin = Actor(actor_id="system:cafe_federation", role="admin", unmasked=True)
    regs = rt.osdk(admin).objects(cafe_dom.CafeRegister).limit(1).all()
    if regs and str(regs[0].shop_name or "").strip():
        return str(regs[0].shop_name).strip()
    if relay is not None:
        for w in relay.list_worlds(ontology_name=rt.ontology.name):
            if str(w.get("world_uri") or "") == rt.world_uri:
                disp = str(w.get("display_name") or "").strip()
                if disp:
                    return disp
    inst_id = str(rt.world_ref.instance_id or "default")
    return "巷口极简咖啡店" if inst_id == "default" else inst_id


def _make_worker_directory_adapter(rt: OntologyRuntime, relay: SQLiteFederationRelay | None) -> ServiceAdapter:
    """Bind ``WorkerDirectoryInterface`` (Requires) to ``SQLiteFederationRelay`` with handshake & CRL."""
    admin = Actor(actor_id="system:cafe_federation", role="admin", unmasked=True)

    _SKILL_TIER_ZH = {"general": "普工", "skilled": "技工", "engineer": "工程师", "executive": "高管"}

    def _list_available_workers(query: str = "") -> list[dict[str, str]]:
        if relay is None:
            return []
        q = str(query or "").strip().lower()
        out: list[dict[str, str]] = []
        for w in relay.list_worlds(ontology_name="std_natural_person"):
            prof = (w.get("provides") or {}).get("public_profile")
            if not isinstance(prof, dict):
                continue
            if prof.get("status") != "active":
                continue
            pid = str(prof.get("person_id") or "")
            name = str(prof.get("full_name") or w.get("display_name") or "")
            if q and q not in pid.lower() and q not in name.lower():
                continue
            raw_tier = str(prof.get("skill_tier") or "general")
            out.append(
                {
                    "自然人编号": pid,
                    "姓名": name,
                    "技能等级": _SKILL_TIER_ZH.get(raw_tier, raw_tier),
                    "当前状态": "正常存续",
                }
            )
        return out

    def _accept_role_binding(
        binding_id: str,
        person_id: str,
        employer_org: str,
        role_name: str,
        hourly_wage: Decimal,
        contracted_hours: Decimal,
    ) -> dict[str, Any]:
        """RFC-0010 v2 P1-7 handshake: create local WorldBinding as 'pending', activate ONLY after remote receipt."""
        pid = str(person_id)
        bound_uri = make_world_uri("std_natural_person", pid)
        asgn = rt.osdk(admin).objects(cafe_dom.BaristaAssignment).get(binding_id)
        disp = asgn.barista_name if asgn is not None else pid
        inst_id = str(rt.world_ref.instance_id or "default")
        scoped_binding_id = binding_id if inst_id == "default" else f"{inst_id}:{binding_id}"
        existing = [
            b
            for b in rt.world_bindings.list(
                slot_kind="role",
                slot_name=role_name,
                bound_world_uri=bound_uri,
                include_revoked=False,
            )
            if b.status in ("pending", "active")
        ]
        if existing:
            wb = existing[0]
        else:
            wb = rt.world_bindings.bind(
                slot_kind="role",
                slot_name=role_name,
                bound_world_uri=bound_uri,
                bound_display_name=disp,
                bound_kind="pooled_ontology",
                contract_ref=binding_id,
                acceptance_mode="direct",
                initial_status="pending",
                binding_id=scoped_binding_id,
                actor_id=f"person:{pid}",
                by_actor=admin,
            )
        if relay is None:
            wb = rt.world_bindings.accept(wb.binding_id, by_actor=admin) if wb.status == "pending" else wb
            if asgn is not None and asgn.status == "PENDING":
                rt.osdk(admin).services.invoke(
                    cafe_dom.CafeCounterService,
                    "activate_barista_assignment",
                    assignment_id=binding_id,
                )
            return {
                "ok": True,
                "binding_id": wb.binding_id,
                "person_world_uri": bound_uri,
                "local_only": True,
            }

        relay.upsert_binding(wb)
        eff_employer_org = _resolve_employer_org(rt, employer_org)
        eff_employer_display_name = _resolve_employer_display_name(rt, relay)
        bind_idem = f"BIND-{binding_id}-{pid}" if inst_id == "default" else f"BIND-{inst_id}-{binding_id}-{pid}"
        msg, _dup = relay.send_service_message(
            idempotency_key=bind_idem,
            from_world_uri=rt.world_uri,
            to_world_uri=bound_uri,
            interface_name="WorkerDirectoryInterface",
            operation="accept_role_binding",
            payload={
                "binding_id": wb.binding_id,
                "person_id": pid,
                "person_world_uri": bound_uri,
                "employer_org": eff_employer_org,
                "employer_display_name": eff_employer_display_name,
                "host_world_uri": rt.world_uri,
                "role_name": role_name,
                "hourly_wage": str(hourly_wage),
                "contracted_hours": str(contracted_hours),
            },
        )
        _deliver_to_sibling_np_world(relay)
        final_msg = relay.get_message(msg.message_id)
        if final_msg is not None and final_msg.status == "delivered":
            if wb.status == "pending":
                wb = rt.world_bindings.accept(wb.binding_id, by_actor=admin)
            relay.upsert_binding(wb)
            if asgn is not None and asgn.status == "PENDING":
                rt.osdk(admin).services.invoke(
                    cafe_dom.CafeCounterService,
                    "activate_barista_assignment",
                    assignment_id=binding_id,
                )
            return {
                "ok": True,
                "binding_id": wb.binding_id,
                "person_world_uri": bound_uri,
                "employer_org": eff_employer_org,
                "employer_display_name": eff_employer_display_name,
                "relay_message_id": msg.message_id,
                "status": "active",
            }
        if final_msg is not None and final_msg.status == "definite_reject":
            rt.world_bindings.revoke(wb.binding_id, reason=final_msg.error_message, by_actor=admin)
            if asgn is not None and asgn.status == "PENDING":
                rt.osdk(admin).services.invoke(
                    cafe_dom.CafeCounterService,
                    "reject_barista_assignment",
                    assignment_id=binding_id,
                    reason=final_msg.error_message or "对端明确拒收",
                )
            rej_reason = final_msg.error_message or "自然人不存在或非正常存续状态"
            return {
                "outcome": "rejected_closed",
                "rejected": True,
                "summary": "对端明确拒收，聘任单已自动关闭",
                "details": {
                    "聘任单编号": binding_id,
                    "上岗状态": "对端拒收",
                    "拒收原因": rej_reason,
                },
                "处理结果": "对端明确拒收，聘任单已自动关闭",
                "聘任单编号": binding_id,
                "上岗状态": "对端拒收",
                "拒收原因": rej_reason,
            }
        has_np = any(
            str(w.get("db_path") or "").startswith("sqlite:///") and ":memory:" not in str(w.get("db_path") or "")
            for w in relay.list_worlds(ontology_name="std_natural_person")
        )
        if not has_np:
            return {
                "ok": True,
                "binding_id": wb.binding_id,
                "person_world_uri": bound_uri,
                "relay_message_id": msg.message_id,
                "status": "pending",
                "summary": "当前虚拟社会尚未注册自然人世界，聘任单已暂存为「待对端确认」；请先在虚拟社会实例化自然人世界，或使用「撤回待确认聘任」取消。",
            }
        return {
            "ok": True,
            "binding_id": wb.binding_id,
            "person_world_uri": bound_uri,
            "relay_message_id": msg.message_id,
            "status": "pending",
        }

    def _notify_binding_revoked(
        person_id: str,
        employer_org: str,
        role_name: str,
        reason: str,
        binding_id: str = "",
    ) -> dict[str, Any]:
        pid = str(person_id)
        bound_uri = make_world_uri("std_natural_person", pid)
        revoked = rt.world_bindings.revoke_by_bound_world(bound_uri, slot_name=role_name, reason=reason, by_actor=admin)
        act = rt.actors.get(f"person:{pid}")
        if act is not None and act.status == "active":
            rt.actors.disable(act.actor_id, by_actor=admin)
        if relay is None:
            return {
                "ok": True,
                "person_world_uri": bound_uri,
                "revoked_count": len(revoked),
                "local_only": True,
            }
        inst_id = str(rt.world_ref.instance_id or "default")
        scoped_bid = (
            binding_id if (not binding_id or inst_id == "default" or ":" in binding_id) else f"{inst_id}:{binding_id}"
        )
        relay.revoke_in_crl(
            revoker_world_uri=rt.world_uri,
            host_world_uri=rt.world_uri,
            bound_world_uri=bound_uri,
            slot_name=role_name,
            binding_id=scoped_bid,
            reason=reason,
        )
        for b in revoked:
            relay.upsert_binding(b)
        eff_employer_org = _resolve_employer_org(rt, employer_org)
        msg, _dup = relay.send_service_message(
            idempotency_key=f"REV-{eff_employer_org}-{pid}-{role_name}-{scoped_bid or len(revoked)}",
            from_world_uri=rt.world_uri,
            to_world_uri=bound_uri,
            interface_name="WorkerDirectoryInterface",
            operation="notify_binding_revoked",
            payload={
                "person_id": pid,
                "person_world_uri": bound_uri,
                "employer_org": eff_employer_org,
                "host_world_uri": rt.world_uri,
                "role_name": role_name,
                "reason": reason,
                "binding_id": scoped_bid,
            },
        )
        _deliver_to_sibling_np_world(relay)
        return {
            "ok": True,
            "person_world_uri": bound_uri,
            "employer_org": eff_employer_org,
            "revoked_count": len(revoked),
            "relay_message_id": msg.message_id,
        }

    return ServiceAdapter(
        {
            "list_available_workers": _list_available_workers,
            "accept_role_binding": _accept_role_binding,
            "notify_binding_revoked": _notify_binding_revoked,
        },
        federated_relay_bound=(relay is not None),
    )


def _make_payroll_settlement_adapter(rt: OntologyRuntime, relay: SQLiteFederationRelay | None) -> ServiceAdapter:
    """Bind ``PayrollSettlementInterface`` (Requires) with strict 3-way settlement over ``SQLiteFederationRelay``.

    Because ``openontology_stdlib.natural_person_runtime`` handles payroll credits under
    ``interface_name="WorkerDirectoryInterface", operation="receive_payroll_credit"``,
    this adapter translates the target interface name strictly at the relay edge.
    """
    admin = Actor(actor_id="system:cafe_payroll", role="admin", unmasked=True)

    def _receive_payroll_credit(
        idempotency_key: str,
        person_id: str,
        amount: Decimal,
        memo: str,
        remittance_id: str = "",
        register_id: str = "",
        assignment_id: str = "",
    ) -> dict[str, Any]:
        """RFC-0010 v2 P0-2 strict 3-way settlement:
        - delivered       -> settle_wage_remittance (in_transit -> paid)
        - definite_reject -> compensate_rejected_wage_remittance (in_transit -> cash)
        - pending/unknown -> NEVER compensate! Keep IN_TRANSIT for idempotent retry!
        """
        _ = assignment_id
        pid = str(person_id)
        bound_uri = make_world_uri("std_natural_person", pid)
        if relay is None:
            if remittance_id:
                rem = rt.osdk(admin).objects(cafe_dom.WageRemittance).get(remittance_id)
                if rem is not None and rem.status == "IN_TRANSIT":
                    rt.osdk(admin).services.invoke(
                        cafe_dom.CafeCounterService,
                        "settle_wage_remittance",
                        remittance_id=remittance_id,
                    )
            return {"ok": True, "person_id": pid, "credited": f"{Decimal(str(amount)):.2f}", "local_only": True}

        inst_id = str(rt.world_ref.instance_id or "default")
        scoped_pay_idem = idempotency_key if inst_id == "default" else f"{inst_id}:{idempotency_key}"
        msg, _dup = relay.send_service_message(
            idempotency_key=scoped_pay_idem,
            from_world_uri=rt.world_uri,
            to_world_uri=bound_uri,
            # Peer std_natural_person_runtime listens on WorkerDirectoryInterface.receive_payroll_credit
            interface_name="WorkerDirectoryInterface",
            operation="receive_payroll_credit",
            payload={"person_id": pid, "amount": str(amount), "flow_direction": "push", "memo": memo},
        )
        _deliver_to_sibling_np_world(relay)
        final_msg = relay.get_message(msg.message_id)
        if final_msg is not None and final_msg.status == "delivered":
            if remittance_id:
                rem = rt.osdk(admin).objects(cafe_dom.WageRemittance).get(remittance_id)
                if rem is not None and rem.status == "IN_TRANSIT":
                    rt.osdk(admin).services.invoke(
                        cafe_dom.CafeCounterService,
                        "settle_wage_remittance",
                        remittance_id=remittance_id,
                    )
            return {
                "ok": True,
                "relay_message_id": msg.message_id,
                "status": "settled",
                "credited": f"{Decimal(str(amount)):.2f}",
            }

        if final_msg is not None and final_msg.status == "definite_reject":
            relay.mark_compensated(msg.message_id, note=f"definite_reject_compensated:{final_msg.error_message}")
            refunded_cash = ""
            if remittance_id:
                rem = rt.osdk(admin).objects(cafe_dom.WageRemittance).get(remittance_id)
                if rem is not None and rem.status == "IN_TRANSIT":
                    comp = rt.osdk(admin).services.invoke(
                        cafe_dom.CafeCounterService,
                        "compensate_rejected_wage_remittance",
                        remittance_id=remittance_id,
                        reason=final_msg.error_message or "自然人账户明确拒收",
                    ).return_value
                    if isinstance(comp, dict):
                        refunded_cash = str(
                            comp.get("恢复后收银现金（元）")
                            or comp.get("当前现金余额（元）")
                            or ""
                        )
            if not refunded_cash and register_id:
                reg_after = rt.osdk(admin).objects(cafe_dom.CafeRegister).get(register_id)
                if reg_after is not None:
                    refunded_cash = f"{reg_after.cash_balance:.2f}"
            rej_reason = final_msg.error_message or "自然人账户不可入账"
            return {
                "outcome": "rejected_compensated",
                "rejected": True,
                "summary": "对端明确拒收，在途工资已全额安全退回收银台",
                "details": {
                    "清算状态": "拒收已退回",
                    "拒收原因": rej_reason,
                    "退回后现金余额（元）": refunded_cash,
                },
                "处理结果": "对端明确拒收，在途工资已全额安全退回收银台",
                "清算状态": "拒收已退回",
                "拒收原因": rej_reason,
                "退回后现金余额（元）": refunded_cash,
            }

        # pending / unknown_outcome: DO NOT COMPENSATE! Keep WageRemittance in IN_TRANSIT!
        return {
            "ok": False,
            "relay_message_id": msg.message_id,
            "status": final_msg.status if final_msg is not None else "pending",
            "note": "对端结果未知或暂未在线，资金保留在途待清算，禁止自动退款，请使用原幂等键重试",
        }

    def _collect_customer_payment(
        idempotency_key: str,
        person_id: str,
        payment_auth_code: str,
        amount: Decimal,
        memo: str,
        settlement_id: str = "",
        order_id: str = "",
        register_id: str = "",
    ) -> dict[str, Any]:
        """跨世界消费收款三态清算：仅对端明确扣款成功才确认入账，明确拒扣自动作废订单且严禁虚增现金。"""
        _ = register_id
        pid = str(person_id)
        amt = Decimal(str(amount))
        bound_uri = make_world_uri("std_natural_person", pid)
        if relay is None:
            if settlement_id:
                ws = rt.osdk(admin).objects(cafe_dom.WalletOrderSettlement).get(settlement_id)
                if ws is not None and ws.status == "IN_TRANSIT":
                    rt.osdk(admin).services.invoke(
                        cafe_dom.CafeCounterService,
                        "settle_wallet_order_payment",
                        settlement_id=settlement_id,
                    )
            return {"ok": True, "person_id": pid, "collected": f"{amt:.2f}", "local_only": True}

        inst_id = str(rt.world_ref.instance_id or "default")
        scoped_idem = idempotency_key if inst_id == "default" else f"{inst_id}:{idempotency_key}"
        msg, _dup = relay.send_service_message(
            idempotency_key=scoped_idem,
            from_world_uri=rt.world_uri,
            to_world_uri=bound_uri,
            interface_name="WorkerDirectoryInterface",
            operation="collect_customer_payment",
            payload={
                "person_id": pid,
                "payment_auth_code": str(payment_auth_code),
                "amount": str(amt),
                "flow_direction": "pull",
                "memo": memo,
                "order_id": str(order_id),
            },
        )
        _deliver_to_sibling_np_world(relay)
        final_msg = relay.get_message(msg.message_id)
        if final_msg is not None and final_msg.status == "delivered":
            if settlement_id:
                ws = rt.osdk(admin).objects(cafe_dom.WalletOrderSettlement).get(settlement_id)
                if ws is not None and ws.status == "IN_TRANSIT":
                    rt.osdk(admin).services.invoke(
                        cafe_dom.CafeCounterService,
                        "settle_wallet_order_payment",
                        settlement_id=settlement_id,
                    )
            return {
                "ok": True,
                "relay_message_id": msg.message_id,
                "status": "settled",
                "collected": f"{amt:.2f}",
                "处理结果": f"已从自然人 {pid} 钱包实时扣款 {amt:.2f} 元并入账门店收银台",
            }
        if final_msg is not None and final_msg.status == "definite_reject":
            relay.mark_compensated(msg.message_id, note=f"wallet_debit_rejected:{final_msg.error_message}")
            rej_reason = final_msg.error_message or "自然人钱包授权或余额校验未通过"
            if settlement_id:
                ws = rt.osdk(admin).objects(cafe_dom.WalletOrderSettlement).get(settlement_id)
                if ws is not None and ws.status == "IN_TRANSIT":
                    rt.osdk(admin).services.invoke(
                        cafe_dom.CafeCounterService,
                        "fail_wallet_order_payment",
                        settlement_id=settlement_id,
                        reason=rej_reason,
                    )
            return {
                "outcome": "rejected_closed",
                "rejected": True,
                "summary": "自然人钱包扣款被拒，关联订单已自动取消，门店现金零变动",
                "details": {
                    "钱包清算单号": settlement_id,
                    "关联订单号": order_id,
                    "扣款结果": "扣款被拒",
                    "拒收原因": rej_reason,
                },
                "处理结果": "自然人钱包扣款被拒，关联订单已自动取消",
                "拒收原因": rej_reason,
            }
        return {
            "ok": False,
            "relay_message_id": msg.message_id,
            "status": final_msg.status if final_msg is not None else "pending",
            "note": "对端自然人世界暂未在线，钱包扣款保留在途清算中，待清算完成后方可制作出杯",
        }

    def _refund_customer_payment(
        idempotency_key: str,
        person_id: str,
        amount: Decimal,
        memo: str,
        settlement_id: str = "",
        order_id: str = "",
    ) -> dict[str, Any]:
        """钱包消费订单撤单或退单后，经共享中继将款项原路退回自然人银行存款账户。"""
        _ = (settlement_id, order_id)
        pid = str(person_id)
        amt = Decimal(str(amount))
        bound_uri = make_world_uri("std_natural_person", pid)
        if relay is None:
            return {"ok": True, "person_id": pid, "refunded": f"{amt:.2f}", "local_only": True}

        inst_id = str(rt.world_ref.instance_id or "default")
        scoped_idem = idempotency_key if inst_id == "default" else f"{inst_id}:{idempotency_key}"
        msg, _dup = relay.send_service_message(
            idempotency_key=scoped_idem,
            from_world_uri=rt.world_uri,
            to_world_uri=bound_uri,
            interface_name="WorkerDirectoryInterface",
            operation="refund_customer_payment",
            payload={"person_id": pid, "amount": str(amt), "flow_direction": "push", "memo": memo},
        )
        _deliver_to_sibling_np_world(relay)
        final_msg = relay.get_message(msg.message_id)
        return {
            "ok": bool(final_msg is not None and final_msg.status == "delivered"),
            "relay_message_id": msg.message_id,
            "status": final_msg.status if final_msg is not None else "pending",
            "refunded": f"{amt:.2f}",
        }

    return ServiceAdapter(
        {
            "receive_payroll_credit": _receive_payroll_credit,
            "collect_customer_payment": _collect_customer_payment,
            "refund_customer_payment": _refund_customer_payment,
        },
        federated_relay_bound=(relay is not None),
    )


def build_runtime(
    brain_db_url: str = "sqlite:///:memory:",
    *,
    db_url: str | None = None,
    adapter_state_dir: str | Path | None = None,
    relay_db_path: str | Path | None = None,
    instance_id: str = "default",
    display_name: str = "",
    world_uri: str = "",
    autonomous_roles: bool = False,
) -> OntologyRuntime:
    """装配极简咖啡店运行态（兼容零参调用、M0 工作台持久化参数、多实例虚拟社会与 RFC-0010 联邦中继）。"""
    eff_inst = str(instance_id or "default").strip() or "default"
    eff_uri = str(world_uri or "").strip() or make_world_uri("mini_cafe", eff_inst)
    rt = OntologyRuntime(
        cafe_dom.mini_cafe,
        db_url=db_url or brain_db_url,
        auto_dispatch=True,
        world_uri=eff_uri,
    )
    if autonomous_roles:
        rt.bind_role(cafe_dom.StoreManagerRole)
        rt.bind_role(cafe_dom.BaristaRole)
    else:
        rt.bind_human_role(cafe_dom.StoreManagerRole)
        rt.bind_human_role(cafe_dom.BaristaRole)
    # 绑定公开自助岗位，确保静态接线体检零未绑定目标
    rt.bind_human_role(cafe_dom.CustomerSelfServiceRole)
    register_default_actors(rt)

    rel_path = resolve_relay_path(relay_db_path=relay_db_path, adapter_state_dir=adapter_state_dir)
    relay = SQLiteFederationRelay(rel_path) if rel_path is not None else None
    if relay is not None:
        from openontology import WorldRef as _WorldRef

        relay.register_world(
            _WorldRef(
                world_uri=rt.world_uri,
                display_name=display_name or ("极简咖啡店" if eff_inst == "default" else eff_inst),
                kind="ontology",
            ),
            runtime_module="examples.person_clockin_demo.runtime.clockin_demo_runtime",
            db_path=rt.db_url,
            provides={
                "category": "enterprise",
                "instance_id": eff_inst,
                "roles": ["StoreManagerRole", "BaristaRole", "CustomerSelfServiceRole"],
                "services": ["CafeCounterService", "CafePublicService"],
                "public_services": ["CafePublicService"],
                "public_roles": ["CustomerSelfServiceRole"],
            },
        )
        rt.bind_actor_directory(_RelaySyncedActorDirectory(rt.actors, rt, relay))

    rt.bind(cafe_dom.WorkerDirectoryInterface, _make_worker_directory_adapter(rt, relay))
    rt.bind(cafe_dom.PayrollSettlementInterface, _make_payroll_settlement_adapter(rt, relay))

    # Persist both downward Service Slot bindings so workbench renders complete 3-interface topology
    if relay is not None:
        np_hosts = [
            w
            for w in relay.list_worlds(ontology_name="std_natural_person")
            if not isinstance((w.get("provides") or {}).get("public_profile"), dict)
        ]
        np_world_uri = str(np_hosts[0]["world_uri"]) if np_hosts else make_world_uri("std_natural_person", "default")
        np_world_disp = str(np_hosts[0].get("display_name") or "标准自然人世界") if np_hosts else "标准自然人世界"
        bootstrap_admin = Actor(actor_id="system:bootstrap", role="admin")
        for slot_name, suffix, label in (
            ("WorkerDirectoryInterface", "SVC-WORKER-DIR", "名录与上岗握手服务"),
            ("PayrollSettlementInterface", "SVC-PAYROLL-SETTLE", "跨世界薪酬清算服务"),
        ):
            svc_bind_id = suffix if eff_inst == "default" else f"{eff_inst}:{suffix}"
            existing_svc_bind = rt.world_bindings.list(
                slot_kind="service",
                slot_name=slot_name,
                include_revoked=False,
            )
            if not existing_svc_bind:
                rt.world_bindings.bind(
                    slot_kind="service",
                    slot_name=slot_name,
                    bound_world_uri=np_world_uri,
                    bound_display_name=f"{np_world_disp} · {label}",
                    bound_kind="ontology",
                    required_interface=slot_name,
                    binding_id=svc_bind_id,
                    acceptance_mode="direct",
                    initial_status="active",
                    by_actor=bootstrap_admin,
                )
    rt._federation_relay = relay  # type: ignore[attr-defined]
    return rt


def run_clockin_demo(
    *,
    use_live_llm: bool = False,
    db_dir: str | Path | None = None,
    verbose: bool = True,
) -> dict[str, Any]:
    """端到端运行纯 RFC-0010 共享中继跨世界闭环演示并返回结构化验收汇总。"""
    _ = use_live_llm  # 兼容命令行参数，纯中继闭环默认确定性执行

    def _say(msg: str) -> None:
        if verbose:
            print(msg, flush=True)

    tmp_ctx: tempfile.TemporaryDirectory[str] | None = None
    if db_dir is not None:
        base = Path(db_dir).expanduser().resolve()
        base.mkdir(parents=True, exist_ok=True)
    else:
        tmp_ctx = tempfile.TemporaryDirectory(prefix="oo_cafe_demo_")
        base = Path(tmp_ctx.name)

    relay_path = base / "relay.sqlite3"
    cafe_db = f"sqlite:///{base / 'mini_cafe.sqlite3'}"
    person_db = f"sqlite:///{base / 'natural_persons.sqlite3'}"

    np_rt = build_natural_person_runtime(db_url=person_db, relay_db_path=relay_path)
    cafe_rt = build_runtime(db_url=cafe_db, relay_db_path=relay_path)

    try:
        relay = SQLiteFederationRelay(relay_path)
        manager_sdk = cafe_rt.osdk(Actor(actor_id="human:manager_default", role="StoreManagerRole"))
        steward_sdk = np_rt.osdk(Actor(actor_id="human:registry_steward", role="PersonRegistrySteward"))
        public_sdk = cafe_rt.osdk(Actor(actor_id="public:guest_demo", role="CustomerSelfServiceRole"))

        # -------------------------------------------------------------
        # 第 1 步：初始化双世界（共享同一个 relay.sqlite3）
        # -------------------------------------------------------------
        reg_res = manager_sdk.services.invoke(
            cafe_dom.CafeCounterService,
            "open_register",
            shop_name="巷口极简咖啡店",
            opening_cash=Decimal("1000.00"),
        ).return_value
        register_id = reg_res["收银台编号"]

        steward_sdk.services.invoke(
            NaturalPersonService,
            "register_person",
            person_id="P-ZHANG",
            full_name="张三",
            skill_tier="skilled",
            initial_deposit=Decimal("200.00"),
        )
        steward_sdk.services.invoke(
            NaturalPersonService,
            "register_person",
            person_id="P-LI",
            full_name="李四",
            skill_tier="general",
            initial_deposit=Decimal("500.00"),
        )
        _say("【步骤 1】双独立本体世界已就绪（共享同一个联邦中继）：")
        _say(f"  - 门店世界 mini_cafe：已开立收银台 {register_id}（期初备用金 1000.00 元，预置 {reg_res['常备饮品数']} 款饮品）")
        _say("  - 自然人世界 std_natural_person：已注册 张三(P-ZHANG, 存款 200.00 元)、李四(P-LI, 存款 500.00 元)")

        # -------------------------------------------------------------
        # 第 2 步：验证自然人主权隐私隔离（RLS）
        # -------------------------------------------------------------
        zhang_np_sdk = np_rt.osdk(
            Actor(actor_id="person:P-ZHANG", role="NaturalPersonRole", rls_tags={"person_id": "P-ZHANG"})
        )
        assert zhang_np_sdk.objects(PersonBalanceSheet).get("P-LI") is None
        _say("【步骤 2】自然人隐私隔离验真：张三查询李四资产负债表 -> None")

        # -------------------------------------------------------------
        # 第 3 步：验证对外公开供给面（顾客自助查菜单、自助点单、查状态）
        # -------------------------------------------------------------
        public_menu = public_sdk.services.invoke(cafe_dom.CafePublicService, "list_public_menu")
        assert len(public_menu) == 5
        first_item = public_menu[0]
        self_order = public_sdk.services.invoke(
            cafe_dom.CafePublicService,
            "self_place_order",
            customer_name="自助顾客小林",
            drink_name=first_item["饮品名称"],
        ).return_value
        self_order_id = self_order["订单编号"]
        self_status = public_sdk.services.invoke(
            cafe_dom.CafePublicService,
            "query_order_status",
            order_id=self_order_id,
        )
        assert self_status["订单状态"] == "待制作"
        _say("【步骤 3】对外公开供给面（CustomerSelfServiceRole）验真：")
        _say(f"  - 自助浏览在售菜单 {len(public_menu)} 款，自助下单 {self_order_id}（{first_item['饮品名称']} {first_item['标准售价（元）']} 元），查单状态：{self_status['订单状态']}")

        # -------------------------------------------------------------
        # 第 4 步：店长查公开名录（无隐私存款字段）并经中继聘任张三（pending -> active）
        # -------------------------------------------------------------
        directory_rows = manager_sdk.call_readonly_service(
            cafe_dom.WorkerDirectoryInterface,
            "list_available_workers",
        )
        assert isinstance(directory_rows, list) and len(directory_rows) >= 2
        for row in directory_rows:
            assert all(k not in row for k in ("deposit_balance", "net_worth", "存款余额", "净资产"))

        hire_res = manager_sdk.services.invoke(
            cafe_dom.CafeCounterService,
            "hire_federated_barista",
            person_id="P-ZHANG",
            barista_name="张三",
            hourly_wage=Decimal("25.00"),
        ).return_value
        assignment_id = hire_res["聘任单编号"]
        asgn_after = cafe_rt.osdk(Actor(actor_id="system:check", role="admin", unmasked=True)).objects(
            cafe_dom.BaristaAssignment
        ).get(assignment_id)
        assert asgn_after is not None and asgn_after.status == "ACTIVE"
        barista_actor = cafe_rt.actors.get("person:P-ZHANG")
        assert barista_actor is not None and barista_actor.status == "active"
        zhang_cafe_sdk = cafe_rt.osdk(Actor(actor_id="person:P-ZHANG", role="BaristaRole"))
        _say("【步骤 4】店长公开名录检索与跨世界握手聘任完成：")
        _say(f"  - 公开名录返回 {len(directory_rows)} 名可聘任自然人（零隐私资产字段泄露）")
        _say(f"  - 聘任单 {assignment_id} 经中继 pending -> active，咖啡店已颁发 BaristaRole 句柄 person:P-ZHANG")

        # -------------------------------------------------------------
        # 第 5 步：验证最小权限隔离（咖啡师越权调店长动作必须拦截）
        # -------------------------------------------------------------
        blocked_manager_ops: list[str] = []
        for op_name, kwargs in (
            ("open_register", {"shop_name": "非法新店", "opening_cash": Decimal("100.00")}),
            ("add_menu_item", {"drink_name": "私房咖啡", "unit_price": Decimal("99.00")}),
            ("dismiss_barista", {"assignment_id": assignment_id, "reason": "越权解聘测试"}),
            ("remit_shift_wage", {"shift_id": "SHF-FAKE"}),
        ):
            try:
                zhang_cafe_sdk.services.invoke(cafe_dom.CafeCounterService, op_name, **kwargs)
            except PermissionDeniedError:
                blocked_manager_ops.append(op_name)
            else:
                raise AssertionError(f"最小权限越权逃逸：BaristaRole 不应允许调用 {op_name}")
        _say(f"【步骤 5】最小权限隔离验真：咖啡师越权调用店长动作 {blocked_manager_ops} 全部被拦截")

        # -------------------------------------------------------------
        # 第 6 步：打卡红线与当班履职（未打卡禁出杯 → 打卡 → 出杯3单/撤1单 → 下班核算）
        # -------------------------------------------------------------
        unclocked_error_code = ""
        try:
            zhang_cafe_sdk.services.invoke(cafe_dom.CafeCounterService, "brew_and_serve", order_id=self_order_id)
        except Exception as exc:
            unclocked_error_code = getattr(exc, "code", type(exc).__name__)
        assert unclocked_error_code == "SHIFT_CLOCK_IN_REQUIRED"

        clock_in_res = zhang_cafe_sdk.services.invoke(
            cafe_dom.CafeCounterService,
            "clock_in",
            register_id=register_id,
            commission_per_cup=Decimal("5.00"),
        ).return_value
        shift_id = clock_in_res["考勤班次单号"]

        served_orders: list[str] = [self_order_id]
        zhang_cafe_sdk.services.invoke(cafe_dom.CafeCounterService, "brew_and_serve", order_id=self_order_id)
        for cust, drink, px in (
            ("王女士", "热拿铁", Decimal("28.00")),
            ("陈先生", "燕麦拿铁", Decimal("35.00")),
        ):
            oid = zhang_cafe_sdk.services.invoke(
                cafe_dom.CafeCounterService,
                "place_order",
                register_id=register_id,
                customer_name=cust,
                drink_name=drink,
                price=px,
            ).return_value["订单编号"]
            zhang_cafe_sdk.services.invoke(cafe_dom.CafeCounterService, "brew_and_serve", order_id=oid)
            served_orders.append(oid)

        cancelled_oid = zhang_cafe_sdk.services.invoke(
            cafe_dom.CafeCounterService,
            "place_order",
            register_id=register_id,
            customer_name="赵先生",
            drink_name="手冲瑰夏",
            price=Decimal("68.00"),
        ).return_value["订单编号"]
        zhang_cafe_sdk.services.invoke(
            cafe_dom.CafeCounterService,
            "cancel_order",
            order_id=cancelled_oid,
            reason="顾客赶地铁临时取消",
        )

        clock_out_res = zhang_cafe_sdk.services.invoke(
            cafe_dom.CafeCounterService,
            "clock_out",
            shift_id=shift_id,
            clocked_in_hours=Decimal("8.00"),
        ).return_value
        computed_wage = Decimal(clock_out_res["核算应发工资（元）"])

        cafe_ledger = cafe_rt.ledger(limit=50)
        zhang_ledger_hits = [r for r in cafe_ledger if r.get("actor_id") == "person:P-ZHANG"]
        _say("【步骤 6】打卡红线与当班履职完成：")
        _say(f"  - 未打卡尝试出杯拦截：{unclocked_error_code}")
        _say(
            f"  - 班次 {shift_id}：出杯 {len(served_orders)} 单、撤单 1 单，下班核算 8.00h × 25.00 + 3 × 5.00 = {computed_wage:.2f} 元"
        )
        _say(f"  - 审计账本已记录 {len(zhang_ledger_hits)} 条真实操作，归属 actor_id = person:P-ZHANG")

        # -------------------------------------------------------------
        # 第 7 步：店长审核班次发起跨世界三态发薪清算（IN_TRANSIT -> SETTLED）
        # -------------------------------------------------------------
        remit_res = manager_sdk.services.invoke(
            cafe_dom.CafeCounterService,
            "remit_shift_wage",
            shift_id=shift_id,
        ).return_value
        remittance_id = remit_res["发薪清算单号"]

        rem_after = cafe_rt.osdk(Actor(actor_id="system:check", role="admin", unmasked=True)).objects(
            cafe_dom.WageRemittance
        ).get(remittance_id)
        assert rem_after is not None and rem_after.status == "SETTLED"

        shop_final = manager_sdk.services.invoke(
            cafe_dom.CafeCounterService,
            "query_shop_summary",
            register_id=register_id,
        )
        bs_after_wage = zhang_np_sdk.objects(PersonBalanceSheet).get("P-ZHANG")
        assert bs_after_wage is not None

        expected_shop_cash = Decimal("1000.00") + Decimal(shop_final["净营业收入（元）"]) - computed_wage
        expected_person_deposit = Decimal("200.00") + computed_wage
        assert Decimal(shop_final["当前现金余额（元）"]) == expected_shop_cash
        assert Decimal(shop_final["在途待清算工资（元）"]) == Decimal("0.00")
        assert bs_after_wage.deposit_balance == expected_person_deposit
        _say("【步骤 7】跨世界三态发薪清算完成（0.00 误差双世界守恒）：")
        _say(f"  - 发薪清算单 {remittance_id}：IN_TRANSIT -> SETTLED（金额 {computed_wage:.2f} 元）")
        _say(f"  - 咖啡店收银台现金：{shop_final['当前现金余额（元）']} 元（在途待清算 0.00 元）")
        _say(f"  - 张三个人存款余额：{bs_after_wage.deposit_balance:.2f} 元（净资产 {bs_after_wage.net_worth:.2f} 元）")

        # -------------------------------------------------------------
        # 第 8 步：张三在自然人世界主动辞职 -> 权威吊销表同步撤权（零窗口）
        # -------------------------------------------------------------
        links = zhang_np_sdk.objects(PersonEmploymentLink).where(person_id="P-ZHANG", status="active").limit(10).all()
        assert len(links) == 1
        emp_link_id = links[0].link_id
        zhang_np_sdk.actions.invoke("PersonEmploymentLink.resign", link_id=emp_link_id)
        emp_link_after = zhang_np_sdk.objects(PersonEmploymentLink).get(emp_link_id)
        assert emp_link_after is not None and emp_link_after.status == "resigned"

        revoked_error_code = ""
        try:
            zhang_cafe_sdk.services.invoke(
                cafe_dom.CafeCounterService,
                "place_order",
                register_id=register_id,
                customer_name="离职后越权测试",
                drink_name="幽灵拿铁",
                price=Decimal("30.00"),
            )
        except PermissionDeniedError as exc:
            revoked_error_code = exc.code
        assert revoked_error_code in {"ACTOR_DISABLED", "BINDING_REVOKED"}
        _say("【步骤 8】张三主动辞职与权威吊销表零窗口撤权验真：")
        _say(f"  - 自然人聘任关系 {emp_link_id} 状态：{emp_link_after.status}")
        _say(f"  - 持旧咖啡师句柄尝试下单 -> 内核当场拦截：{revoked_error_code}")

        return {
            "register_id": register_id,
            "assignment_id": assignment_id,
            "shift_id": shift_id,
            "remittance_id": remittance_id,
            "remittance_status": rem_after.status,
            "public_menu_count": len(public_menu),
            "public_self_order_id": self_order_id,
            "public_directory_count": len(directory_rows),
            "blocked_manager_ops": blocked_manager_ops,
            "unclocked_brew_error_code": unclocked_error_code,
            "served_orders": served_orders,
            "cancelled_order": cancelled_oid,
            "zhang_ledger_entries": len(zhang_ledger_hits),
            "wage_paid": f"{computed_wage:.2f}",
            "shop_final": shop_final,
            "zhang_balance_after_wage": f"{bs_after_wage.deposit_balance:.2f}",
            "zhang_final_net_worth": f"{bs_after_wage.net_worth:.2f}",
            "employment_status_after_exit": emp_link_after.status,
            "stale_handle_error_code": revoked_error_code,
            "relay_worlds_count": len(relay.list_worlds()),
        }
    finally:
        np_rt.close()
        cafe_rt.close()
        if tmp_ctx is not None:
            tmp_ctx.cleanup()
