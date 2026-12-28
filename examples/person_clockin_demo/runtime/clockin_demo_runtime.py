"""极简咖啡店运行态装配 + 自然人跨世界双句柄上岗演示引擎（PSM 层）。

展示 OpenOntology v4 中「独立主权自然人本体（std_natural_person）」与「业务组织本体（mini_cafe）」
的跨世界正交组合：
1. 自然人活在自己的 ``PersonWorldPool``（严格按 ``person_id`` 行级隐私隔离，自有复式资产负债表与 ``@objective``）；
2. 咖啡店活在自己独立的 ``OntologyRuntime(mini_cafe)``（自有收银现金守恒红线、订单状态机与审计账本）；
3. 上岗（``hire_person_into_enterprise``）：将自然人注册进咖啡店 ``ActorDirectory``，发给自然人双句柄 ``PersonWorkContext``
   （``person_osdk`` + ``employer_osdk`` + 编译后的 ``@sop``），自然人以真实 ``person:<id>`` 身份履职；
4. 绩效发薪与消费决策：咖啡店扣款发薪 ↔ 自然人个人资产负债表入账 ↔ 有限理性（或可选 DeepSeek）自主消费结算；
5. 离岗（``terminate_employment``）：个人聘任关系转终态 + 咖啡店岗位身份原子禁用，旧句柄立即触发 ``ACTOR_DISABLED``。
"""

from __future__ import annotations

from decimal import Decimal
import os
from pathlib import Path
from typing import Any

from openontology import Actor, IncentiveContract, PermissionDeniedError, make_world_uri
from openontology.runtime import (
    ActorDirectory,
    ActorRecord,
    OntologyRuntime,
    SQLiteFederationRelay,
    ServiceAdapter,
)
from openontology_stdlib.l1.natural_person import (
    NaturalPerson,
    PersonBalanceSheet,
    PersonEmploymentLink,
    PersonPeriodLedger,
)
from openontology_stdlib.natural_person_runtime import (
    EVENT_TOPIC_BINDING_REVOKED,
    build_runtime as build_natural_person_runtime,
    process_natural_person_relay_inbox,
    resolve_relay_path,
)
from openontology_stdlib.person_pool import (
    BoundedRationalityPersonBrain,
    DeepSeekOSDKPersonBrain,
    PersonWorldPool,
)

from examples.person_clockin_demo.domain import mini_cafe_domain as cafe_dom


def register_default_actors(runtime: OntologyRuntime) -> None:
    """为独立运行咖啡店工作台预置一名默认店长/咖啡师身份（自然人上岗时将动态注册 `person:<id>`）。"""
    admin = Actor(actor_id="system:bootstrap", role="admin")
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
                    for asgn in admin_sdk.objects(cafe_dom.BaristaAssignment).where(person_id=pid, status="ACTIVE").limit(10).all():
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


def _make_worker_directory_adapter(rt: OntologyRuntime, relay: SQLiteFederationRelay | None) -> ServiceAdapter:
    """Bind ``WorkerDirectoryInterface`` (Service Slot) to ``SQLiteFederationRelay`` with auto-compensation."""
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
        """RFC-0010 v2 P1-7 handshake: always create local WorldBinding as 'pending', activate ONLY after remote receipt."""
        pid = str(person_id)
        bound_uri = make_world_uri("std_natural_person", pid)
        asgn = rt.osdk(admin).objects(cafe_dom.BaristaAssignment).get(binding_id)
        disp = asgn.barista_name if asgn is not None else pid
        inst_id = str(rt.world_ref.instance_id or "default")
        scoped_binding_id = binding_id if inst_id == "default" else f"{inst_id}:{binding_id}"
        existing = [
            b
            for b in rt.world_bindings.list(slot_kind="role", slot_name=role_name, bound_world_uri=bound_uri, include_revoked=False)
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
            # Local standalone / sandbox-intercept rehearsal: activate locally
            wb = rt.world_bindings.accept(wb.binding_id, by_actor=admin) if wb.status == "pending" else wb
            if asgn is not None and asgn.status == "PENDING":
                rt.osdk(admin).services.invoke(cafe_dom.CafeCounterService, "activate_barista_assignment", assignment_id=binding_id)
            return {"ok": True, "binding_id": wb.binding_id, "local_only": True}

        relay.upsert_binding(wb)
        eff_employer_org = (
            employer_org
            if inst_id == "default"
            else f"{rt.ontology.name}/{inst_id}"
        )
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
                "employer_org": eff_employer_org,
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
                rt.osdk(admin).services.invoke(cafe_dom.CafeCounterService, "activate_barista_assignment", assignment_id=binding_id)
            return {"ok": True, "binding_id": wb.binding_id, "relay_message_id": msg.message_id, "status": "active"}
        if final_msg is not None and final_msg.status == "definite_reject":
            rt.world_bindings.revoke(wb.binding_id, reason=final_msg.error_message, by_actor=admin)
            if asgn is not None and asgn.status == "PENDING":
                rt.osdk(admin).services.invoke(
                    cafe_dom.CafeCounterService,
                    "reject_barista_assignment",
                    assignment_id=binding_id,
                    reason=final_msg.error_message or "对端明确拒收",
                )
            # Cleanly reconciled business rejection — return structured receipt (NOT RuntimeError / DEAD_LETTER!)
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
        # Pending / unknown: remain pending safely until peer comes online (tell operator clearly if NP world not yet registered!)
        has_np = any(
            str(w.get("db_path") or "").startswith("sqlite:///") and ":memory:" not in str(w.get("db_path") or "")
            for w in relay.list_worlds(ontology_name="std_natural_person")
        )
        if not has_np:
            return {
                "ok": True,
                "binding_id": wb.binding_id,
                "relay_message_id": msg.message_id,
                "status": "pending",
                "summary": "当前虚拟社会尚未注册自然人世界，聘任单已暂存为「待对端确认」；请先在虚拟社会实例化自然人世界，或使用「撤回待确认聘任」取消。",
            }
        return {"ok": True, "binding_id": wb.binding_id, "relay_message_id": msg.message_id, "status": "pending"}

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
        - unknown_outcome -> NEVER compensate! Keep IN_TRANSIT for idempotent retry!
        """
        _ = (register_id, assignment_id)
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
            interface_name="WorkerDirectoryInterface",
            operation="receive_payroll_credit",
            payload={"person_id": pid, "amount": str(amount), "memo": memo},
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
            return {"ok": True, "relay_message_id": msg.message_id, "status": "settled", "credited": f"{Decimal(str(amount)):.2f}"}

        if final_msg is not None and final_msg.status == "definite_reject":
            relay.mark_compensated(msg.message_id, note=f"definite_reject_compensated:{final_msg.error_message}")
            # Fix exact return key ("恢复后收银现金（元）") & fallback query to guarantee non-empty cash balance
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
            # Cleanly reconciled business rejection — return structured refund receipt (ZERO DEAD_LETTER!)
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
            return {"ok": True, "revoked_count": len(revoked), "local_only": True}
        inst_id = str(rt.world_ref.instance_id or "default")
        scoped_bid = binding_id if (not binding_id or inst_id == "default" or ":" in binding_id) else f"{inst_id}:{binding_id}"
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
        eff_employer_org = (
            employer_org
            if inst_id == "default"
            else f"{rt.ontology.name}/{inst_id}"
        )
        msg, _dup = relay.send_service_message(
            idempotency_key=f"REV-{eff_employer_org}-{pid}-{role_name}-{scoped_bid or len(revoked)}",
            from_world_uri=rt.world_uri,
            to_world_uri=bound_uri,
            interface_name="WorkerDirectoryInterface",
            operation="notify_binding_revoked",
            payload={
                "person_id": pid,
                "employer_org": eff_employer_org,
                "role_name": role_name,
                "reason": reason,
                "binding_id": scoped_bid,
            },
        )
        _deliver_to_sibling_np_world(relay)
        return {"ok": True, "revoked_count": len(revoked), "relay_message_id": msg.message_id}

    return ServiceAdapter(
        {
            "list_available_workers": _list_available_workers,
            "accept_role_binding": _accept_role_binding,
            "receive_payroll_credit": _receive_payroll_credit,
            "notify_binding_revoked": _notify_binding_revoked,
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
        rt.bind_role(cafe_dom.BaristaRole)
    else:
        rt.bind_human_role(cafe_dom.BaristaRole)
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
                "roles": ["BaristaRole"],
                "services": ["CafeCounterService"],
            },
        )
        rt.bind_actor_directory(_RelaySyncedActorDirectory(rt.actors, rt, relay))

    rt.bind(cafe_dom.WorkerDirectoryInterface, _make_worker_directory_adapter(rt, relay))
    # Persist cafe's downward Service Slot binding so live workbench displays both Inward & Requires groups
    if relay is not None:
        np_hosts = [
            w
            for w in relay.list_worlds(ontology_name="std_natural_person")
            if not isinstance((w.get("provides") or {}).get("public_profile"), dict)
        ]
        np_world_uri = str(np_hosts[0]["world_uri"]) if np_hosts else make_world_uri("std_natural_person", "default")
        np_world_disp = str(np_hosts[0].get("display_name") or "标准自然人世界") if np_hosts else "标准自然人世界"
        svc_bind_id = "SVC-WORKER-DIR" if eff_inst == "default" else f"{eff_inst}:SVC-WORKER-DIR"
        existing_svc_bind = rt.world_bindings.list(
            slot_kind="service",
            slot_name="WorkerDirectoryInterface",
            include_revoked=False,
        )
        if not existing_svc_bind:
            rt.world_bindings.bind(
                slot_kind="service",
                slot_name="WorkerDirectoryInterface",
                bound_world_uri=np_world_uri,
                bound_display_name=f"{np_world_disp} · 名录与薪酬服务",
                bound_kind="ontology",
                required_interface="WorkerDirectoryInterface",
                binding_id=svc_bind_id,
                acceptance_mode="direct",
                initial_status="active",
                by_actor=Actor(actor_id="system:bootstrap", role="admin"),
            )
    rt._federation_relay = relay  # type: ignore[attr-defined]
    return rt


def run_clockin_demo(
    *,
    use_live_llm: bool = False,
    db_dir: str | Path | None = None,
    verbose: bool = True,
) -> dict[str, Any]:
    """端到端运行「自然人到极简咖啡店上岗」完整演示并返回结构化验证结果。"""
    def _say(msg: str) -> None:
        if verbose:
            print(msg, flush=True)

    if db_dir is not None:
        base = Path(db_dir)
        base.mkdir(parents=True, exist_ok=True)
        cafe_db = f"sqlite:///{base / 'mini_cafe.sqlite3'}"
        person_db = f"sqlite:///{base / 'natural_persons.sqlite3'}"
    else:
        cafe_db = "sqlite:///:memory:"
        person_db = "sqlite:///:memory:"

    cafe_rt = build_runtime(db_url=cafe_db)
    pool = PersonWorldPool(db_url=person_db)
    llm_brain: DeepSeekOSDKPersonBrain | None = None

    try:
        # -------------------------------------------------------------
        # 第 1 步：初始化两个相互独立的本体世界（极简咖啡店 + 自然人世界池）
        # -------------------------------------------------------------
        cafe_admin = cafe_rt.osdk(Actor(actor_id="system:cafe_owner", role="admin", unmasked=True))
        reg_res = cafe_admin.services.invoke(
            cafe_dom.CafeCounterService,
            "open_register",
            shop_name="巷口极简咖啡店",
            opening_cash=Decimal("1000.00"),
        ).return_value
        register_id = reg_res["收银台编号"]

        pool.register_person(
            person_id="P-ZHANG",
            full_name="张三",
            skill_tier="skilled",
            initial_deposit=Decimal("200.00"),
            survival_floor=Decimal("1.50"),
            leisure_weight=Decimal("0.55"),
            wealth_weight=Decimal("0.35"),
        )
        pool.register_person(
            person_id="P-LI",
            full_name="李四",
            skill_tier="general",
            initial_deposit=Decimal("500.00"),
            survival_floor=Decimal("1.50"),
        )
        _say("【步骤 1】两个独立本体世界就绪：")
        _say(f"  - 业务本体 mini_cafe：已开立收银台 {register_id}（期初备用金 1000.00 元）")
        _say("  - 自然人本体 std_natural_person：已注册自然人 张三(P-ZHANG, 存款 200.00 元)、李四(P-LI, 存款 500.00 元)")

        # -------------------------------------------------------------
        # 第 2 步：验证自然人主权隐私隔离（RLS）
        # -------------------------------------------------------------
        zhang_sdk = pool.person_osdk("P-ZHANG")
        li_visible_to_zhang = zhang_sdk.objects(PersonBalanceSheet).get("P-LI")
        assert li_visible_to_zhang is None, "RLS 越权：张三不应看到李四资产负债表"
        _say("【步骤 2】自然人隐私隔离验真：张三查询李四资产负债表 -> None（严格行级隔离）")

        # -------------------------------------------------------------
        # 第 3 步：张三跨世界双句柄上岗至极简咖啡店 BaristaRole
        # -------------------------------------------------------------
        barista_contract = IncentiveContract(
            contract_id="CAFE-BARISTA-001",
            employer_org="mini_cafe",
            role_name="BaristaRole",
            base_salary=Decimal("120.00"),
            kpi_bonus_rates={"orders_served": Decimal("5.00")},
            min_kpi_thresholds={"orders_served": Decimal("1")},
            consecutive_miss_limit=2,
        )
        work_ctx = pool.hire_person_into_enterprise(
            person_id="P-ZHANG",
            employer_org="mini_cafe",
            employer_rt=cafe_rt,
            role_name="BaristaRole",
            wage_rate=Decimal("15.00"),
            contracted_hours=Decimal("8.00"),
            incentive_contract=barista_contract,
        )
        assert work_ctx.employer_osdk is not None
        assert work_ctx.employer_actor_id == "person:P-ZHANG"
        _say("【步骤 3】跨世界双句柄上岗成功（零浏览器、纯进程内受控 OSDK）：")
        _say(f"  - 自然人身份：{work_ctx.full_name} ({work_ctx.person_id}) -> 企业岗位：{work_ctx.employer_org}.{work_ctx.employer_role}")
        _say(f"  - 下发企业岗位 @sop：{work_ctx.employer_sop_handbook_text()}")
        _say(f"  - 授权企业工具数：{len(work_ctx.employer_tool_schemas())} 个")

        # -------------------------------------------------------------
        # 第 4 步：张三持 employer_osdk 在咖啡店真实履职（接 4 单、出 3 杯、撤 1 单）
        # -------------------------------------------------------------
        emp_sdk = work_ctx.employer_osdk
        served_orders: list[str] = []
        for cust, drink, px in (
            ("王女士", "燕麦拿铁", Decimal("35.00")),
            ("陈先生", "美式冰咖", Decimal("28.00")),
            ("林同学", "澳白咖啡", Decimal("42.00")),
        ):
            oid = emp_sdk.services.invoke(
                cafe_dom.CafeCounterService,
                "place_order",
                register_id=register_id,
                customer_name=cust,
                drink_name=drink,
                price=px,
            ).return_value["订单编号"]
            emp_sdk.services.invoke(cafe_dom.CafeCounterService, "brew_and_serve", order_id=oid)
            served_orders.append(oid)

        # 演示逆向撤单红线：顾客临时改主意，未出杯前可撤销，不计入营收
        cancelled_oid = emp_sdk.services.invoke(
            cafe_dom.CafeCounterService,
            "place_order",
            register_id=register_id,
            customer_name="赵先生",
            drink_name="手冲瑰夏",
            price=Decimal("68.00"),
        ).return_value["订单编号"]
        emp_sdk.services.invoke(
            cafe_dom.CafeCounterService,
            "cancel_order",
            order_id=cancelled_oid,
            reason="顾客赶地铁临时取消",
        )

        # 核对企业账本：确由真实自然人 actor_id='person:P-ZHANG' 留痕
        cafe_ledger = cafe_rt.ledger(limit=20)
        zhang_ledger_hits = [r for r in cafe_ledger if r.get("actor_id") == "person:P-ZHANG"]
        assert len(zhang_ledger_hits) >= 7
        shop_before_wage = cafe_admin.services.invoke(
            cafe_dom.CafeCounterService, "query_shop_summary", register_id=register_id
        )
        _say("【步骤 4】张三在咖啡店实盘履职完成：")
        _say(
            f"  - 出杯 {len(served_orders)} 单（{', '.join(served_orders)}），取消 1 单（{cancelled_oid}），"
            f"咖啡店营收 {shop_before_wage['累计营业收入（元）']} 元，现金余额 {shop_before_wage['当前现金余额（元）']} 元"
        )
        _say(f"  - 咖啡店审计账本已记录 {len(zhang_ledger_hits)} 条真实操作，归属 actor_id = person:P-ZHANG")

        # -------------------------------------------------------------
        # 第 5 步：绩效发薪（双世界守恒联动）+ 自然人自主生活消费结算
        # -------------------------------------------------------------
        payout = pool.evaluate_manager_incentive(
            person_id="P-ZHANG",
            employer_org="mini_cafe",
            kpis={"orders_served": Decimal(len(served_orders))},
        )
        # 咖啡店收银台同步支取对应工资，保持跨世界资金守恒
        cafe_admin.services.invoke(
            cafe_dom.CafeCounterService,
            "pay_barista_wage",
            register_id=register_id,
            amount=payout.total_pay,
        )
        bs_after_wage = pool.get_balance_sheet("P-ZHANG")

        # 自然人依据自身 @objective 效用函数执行本期消费与储蓄决策
        # （由于本班绩效工资已按 IncentiveContract 全额发放，本期生活结算传 wage_rate=0 仅执行消费与效用落账）
        used_llm = False
        llm_rationale = ""
        if use_live_llm and (os.environ.get("DEEPSEEK_API_KEY") or os.environ.get("OO_SIM_API_KEY")):
            llm_brain = DeepSeekOSDKPersonBrain()
            p_obj = pool.get_person("P-ZHANG")
            decision = llm_brain.decide_period(
                person=p_obj,
                balance_sheet=bs_after_wage,
                objective=pool.get_objective("P-ZHANG"),
                active_employment=None,
                goods_price=Decimal("30.00"),
                macro_headline="巷口咖啡店经营稳健，当班绩效薪资已准时到账，周边物价平稳。",
                period=1,
            )
            used_llm = llm_brain.llm_calls > 0 and llm_brain.llm_fallbacks == 0
            llm_rationale = decision.rationale_zh
            # 按决策结果经受控 OSDK 扣减生活消费并落账本期效用
            if decision.chosen_consumption_spend > Decimal("0.00"):
                zhang_sdk.actions.invoke(
                    "NaturalPersonService.debit_expense",
                    person_id="P-ZHANG",
                    amount=decision.chosen_consumption_spend,
                )
            zhang_sdk.actions.invoke(
                "NaturalPersonService.settle_period_utility",
                person_id="P-ZHANG",
                period=1,
                labor_hours=Decimal("8.00"),
                consumption_qty=decision.chosen_consumption_qty,
                consumption_spend=decision.chosen_consumption_spend,
                price_level=Decimal("30.00"),
                wage_income=payout.total_pay,
            )
        else:
            fast_brain = BoundedRationalityPersonBrain()
            p_obj = pool.get_person("P-ZHANG")
            decision = fast_brain.decide_period(
                person=p_obj,
                balance_sheet=bs_after_wage,
                objective=pool.get_objective("P-ZHANG"),
                active_employment=None,
                goods_price=Decimal("30.00"),
            )
            if decision.chosen_consumption_spend > Decimal("0.00"):
                zhang_sdk.actions.invoke(
                    "NaturalPersonService.debit_expense",
                    person_id="P-ZHANG",
                    amount=decision.chosen_consumption_spend,
                )
            zhang_sdk.actions.invoke(
                "NaturalPersonService.settle_period_utility",
                person_id="P-ZHANG",
                period=1,
                labor_hours=Decimal("8.00"),
                consumption_qty=decision.chosen_consumption_qty,
                consumption_spend=decision.chosen_consumption_spend,
                price_level=Decimal("30.00"),
                wage_income=payout.total_pay,
            )

        bs_end = pool.get_balance_sheet("P-ZHANG")
        period_rec = zhang_sdk.objects(PersonPeriodLedger).get("P-ZHANG::P1")
        shop_final = cafe_admin.services.invoke(
            cafe_dom.CafeCounterService, "query_shop_summary", register_id=register_id
        )
        _say("【步骤 5】发薪与自然人生活结算完成（双世界严格守恒）：")
        _say(
            f"  - 绩效发薪：{payout.base_salary:.2f} 底薪 + {payout.bonus:.2f} 提成 = {payout.total_pay:.2f} 元"
        )
        _say(
            f"  - 咖啡店收银台终态：现金 {shop_final['当前现金余额（元）']} 元"
            f"（1000.00 期初 + {shop_final['累计营业收入（元）']} 营收 - {shop_final['累计已发工资（元）']} 工资）"
        )
        _say(
            f"  - 张三个人资产负债表：发薪后存款 {bs_after_wage.deposit_balance:.2f} 元 -> "
            f"消费 {decision.chosen_consumption_spend:.2f} 元 -> 期末净资产 {bs_end.net_worth:.2f} 元，"
            f"本期实现效用 {period_rec.realized_utility}"
        )
        if llm_rationale:
            _say(f"  - DeepSeek 自然人自述理由：{llm_rationale}")

        # -------------------------------------------------------------
        # 第 6 步：张三辞职离岗 -> 原子回收企业权限（零幽灵员工）
        # -------------------------------------------------------------
        pool.terminate_employment(person_id="P-ZHANG", employer_org="mini_cafe", mode="resigned")
        emp_link_after = zhang_sdk.objects(PersonEmploymentLink).get(work_ctx.employment_link_id)
        assert emp_link_after is not None and emp_link_after.status == "resigned"

        revoked_error_code = ""
        try:
            work_ctx.employer_osdk.services.invoke(
                cafe_dom.CafeCounterService,
                "place_order",
                register_id=register_id,
                customer_name="离职后越权测试",
                drink_name="幽灵拿铁",
                price=Decimal("30.00"),
            )
        except PermissionDeniedError as exc:
            revoked_error_code = exc.code
        assert revoked_error_code == "ACTOR_DISABLED"
        _say("【步骤 6】张三辞职离岗与权限原子回收验真：")
        _say(f"  - 个人上岗关系状态：{emp_link_after.status}（已主动离职）")
        _say(f"  - 持旧企业句柄尝试下单 -> 内核当场拦截：{revoked_error_code}（零幽灵员工）")

        return {
            "register_id": register_id,
            "served_orders": served_orders,
            "cancelled_order": cancelled_oid,
            "zhang_ledger_entries": len(zhang_ledger_hits),
            "wage_paid": f"{payout.total_pay:.2f}",
            "shop_final": shop_final,
            "zhang_balance_after_wage": f"{bs_after_wage.deposit_balance:.2f}",
            "zhang_consumption_spend": f"{decision.chosen_consumption_spend:.2f}",
            "zhang_final_net_worth": f"{bs_end.net_worth:.2f}",
            "zhang_realized_utility": str(period_rec.realized_utility),
            "employment_status_after_exit": emp_link_after.status,
            "stale_handle_error_code": revoked_error_code,
            "used_live_llm": used_llm,
            "llm_rationale": llm_rationale,
        }
    finally:
        if llm_brain is not None:
            llm_brain.close()
        pool.close()
        cafe_rt.close()
