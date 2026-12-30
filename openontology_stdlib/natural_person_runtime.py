"""Standard Persistent Pooled Runtime for ``std_natural_person`` (RFC-0010 v2).

Implements:
* Pooled logical ``WorldInstance`` projection via ``PooledWorldRuntime`` (per-person RLS isolation).
* Synchronous authoritative CRL revocation write on ``PersonEmploymentLink.resign`` (ZERO window, P0-1).
* Strict ``DefiniteRejectError`` vs unknown-outcome distinction on inbound payroll & binding requests (P0-2).
* Idempotent, loop-free ``notify_binding_revoked`` handling neutral ``terminated`` state (P1-8).
* Single-world sandbox relay isolation (``OO_FEDERATION_RELAY_MODE=sandbox_intercept``, P0-3).
"""

from __future__ import annotations

from decimal import Decimal
import os
from pathlib import Path
from typing import Any

from openontology import Actor, InvariantError, WorldRef, make_world_uri
from openontology.runtime import (
    DefiniteRejectError,
    OntologyRuntime,
    PooledWorldRuntime,
    SQLiteFederationRelay,
    set_counter_default_mode,
)

from .l1.natural_person import (
    NaturalPerson,
    NaturalPersonRole,
    NaturalPersonService,
    PersonalReceptionRole,
    PersonBalanceSheet,
    PersonEmploymentLink,
    PersonRegistrySteward,
    natural_person,
)


EVENT_TOPIC_BINDING_REVOKED = "world.binding.revoked"


def resolve_relay_path(
    *,
    relay_db_path: str | Path | None = None,
    adapter_state_dir: str | Path | None = None,
) -> Path | None:
    if relay_db_path:
        return Path(relay_db_path).expanduser().resolve()
    # Single-world sandbox MUST NEVER read/write live relay (RFC-0010 v2 P0-3)
    if os.environ.get("OO_FEDERATION_RELAY_MODE", "").strip() == "sandbox_intercept":
        return None
    env_p = os.environ.get("OO_FEDERATION_RELAY_DB", "").strip()
    if env_p:
        return Path(env_p).expanduser().resolve()
    if adapter_state_dir is not None:
        return Path(adapter_state_dir).expanduser().resolve() / "relay.sqlite3"
    return None


def _sync_person_mirrors(
    rt: OntologyRuntime,
    pool: PooledWorldRuntime,
    relay: SQLiteFederationRelay | None,
) -> None:
    """Mirror all NaturalPerson rows to ActorDirectory (RLS-locked) & public non-sensitive relay catalog."""
    admin = Actor(actor_id="system:np_steward", role="admin", unmasked=True)
    sdk = rt.osdk(admin)
    persons = sdk.objects(NaturalPerson).limit(1000).all()
    for p in persons:
        pid = str(p.person_id)
        if p.status == "active":
            pool.ensure_subject_actor(
                pid,
                display_name=str(p.full_name),
                actor_id=f"person:{pid}",
                by_actor=admin,
            )
        else:
            existing = rt.actors.get(f"person:{pid}")
            if existing is not None and existing.status == "active":
                rt.actors.disable(existing.actor_id, by_actor=admin)
        if relay is not None:
            # STRICT PRIVACY BOUNDARY: ZERO deposit/equity/loan fields ever enter relay_worlds!
            relay.register_world(
                WorldRef.for_ontology(
                    natural_person.name,
                    instance_id=pid,
                    display_name=str(p.full_name),
                    pooled=True,
                ),
                runtime_module="openontology_stdlib.natural_person_runtime",
                db_path=rt.db_url,
                provides={
                    "services": ["WorkerDirectoryInterface"],
                    "agents": ["WorkerAgentInterface", "PersonalReceptionRole"],
                    "public_roles": [{"name": "PersonalReceptionRole", "label": "个人私聊与洽谈"}],
                    "events": [EVENT_TOPIC_BINDING_REVOKED],
                    "subject_role": "NaturalPersonRole",
                    "subject_actor_id": f"person:{pid}",
                    "public_profile": {
                        "person_id": pid,
                        "full_name": str(p.full_name),
                        "skill_tier": str(p.skill_tier),
                        "status": str(p.status),
                    },
                },
            )


def process_natural_person_relay_inbox(
    rt: OntologyRuntime,
    relay: SQLiteFederationRelay,
) -> int:
    """Drain & idempotently process pending cross-world Service Slot messages targeting std_natural_person."""
    admin = Actor(actor_id="system:np_relay", role="admin", unmasked=True)
    sdk = rt.osdk(admin)
    handled = 0
    candidate_uris = {rt.world_uri, make_world_uri(natural_person.name, "default")}
    for p in sdk.objects(NaturalPerson).limit(1000).all():
        candidate_uris.add(make_world_uri(natural_person.name, str(p.person_id)))
    # Also scan relay_messages for any unknown person_id targeting std_natural_person so definite_reject fires cleanly!
    with relay._connect() as conn:
        rows = conn.execute(
            "SELECT DISTINCT to_world_uri FROM relay_messages WHERE to_world_uri LIKE ? AND status IN ('pending', 'unknown_outcome')",
            (f"world://{natural_person.name}/%",),
        ).fetchall()
    for r in rows:
        candidate_uris.add(str(r["to_world_uri"]))

    for target_uri in sorted(candidate_uris):
        for msg in relay.pending_messages_for(target_uri):
            def _handle(payload: dict[str, Any], op_name: str = msg.operation) -> dict[str, Any]:
                if op_name == "accept_role_binding":
                    pid = str(payload["person_id"])
                    p_obj = sdk.objects(NaturalPerson).get(pid)
                    if p_obj is None or p_obj.status != "active":
                        raise DefiniteRejectError(
                            f"自然人 {pid} 不存在或已非存续状态，明确拒收上岗绑定",
                            code="PERSON_NOT_ACTIVE",
                        )
                    link_id = sdk.services.invoke(
                        NaturalPersonService,
                        "bind_employment",
                        person_id=pid,
                        employer_org=str(payload["employer_org"]),
                        bound_role=str(payload["role_name"]),
                        wage_rate=Decimal(str(payload.get("hourly_wage", "25.00"))),
                        contracted_hours=Decimal(str(payload.get("contracted_hours", "8.00"))),
                        binding_id=str(payload.get("binding_id", "")),
                    ).return_value
                    return {"ok": True, "person_id": pid, "link_id": str(link_id)}

                if op_name == "receive_payroll_credit":
                    pid = str(payload["person_id"])
                    p_obj = sdk.objects(NaturalPerson).get(pid)
                    if p_obj is None or p_obj.status != "active":
                        raise DefiniteRejectError(
                            f"自然人 {pid} 账户不可入账（不存在或已注销/资不抵债），明确拒收",
                            code="PERSON_ACCOUNT_INACTIVE",
                        )
                    amt = Decimal(str(payload["amount"]))
                    new_bal = sdk.services.invoke(
                        NaturalPersonService,
                        "credit_income",
                        person_id=pid,
                        amount=amt,
                        income_kind="wage",
                    ).return_value
                    bs = sdk.objects(PersonBalanceSheet).get(pid)
                    return {
                        "ok": True,
                        "person_id": pid,
                        "credited": f"{amt:.2f}",
                        "deposit_balance": f"{Decimal(str(new_bal)):.2f}",
                        "net_worth": f"{bs.net_worth:.2f}" if bs is not None else f"{Decimal(str(new_bal)):.2f}",
                    }

                if op_name == "collect_customer_payment":
                    pid = str(payload.get("person_id") or "").strip()
                    auth_code = str(payload.get("payment_auth_code") or "").strip()
                    amt = Decimal(str(payload["amount"]))
                    try:
                        res = sdk.services.invoke(
                            NaturalPersonService,
                            "consume_payment_auth",
                            person_id=pid,
                            payment_auth_code=auth_code,
                            amount=amt,
                        ).return_value
                    except InvariantError as exc:
                        raise DefiniteRejectError(str(exc), code=exc.code) from exc
                    return {
                        "ok": True,
                        "person_id": pid,
                        "payment_auth_code": auth_code,
                        "debited": f"{amt:.2f}",
                        "deposit_balance": str(res.get("扣后存款余额（元）") or ""),
                        "net_worth": str(res.get("扣后净资产（元）") or ""),
                    }

                if op_name == "refund_customer_payment":
                    pid = str(payload.get("person_id") or "").strip()
                    p_obj = sdk.objects(NaturalPerson).get(pid)
                    if p_obj is None or p_obj.status != "active":
                        raise DefiniteRejectError(
                            f"自然人 {pid} 账户不可退回入账（不存在或非正常存续状态），明确拒收",
                            code="PERSON_ACCOUNT_INACTIVE",
                        )
                    amt = Decimal(str(payload["amount"]))
                    new_bal = sdk.services.invoke(
                        NaturalPersonService,
                        "credit_income",
                        person_id=pid,
                        amount=amt,
                        income_kind="other",
                    ).return_value
                    bs = sdk.objects(PersonBalanceSheet).get(pid)
                    return {
                        "ok": True,
                        "person_id": pid,
                        "refunded": f"{amt:.2f}",
                        "deposit_balance": f"{Decimal(str(new_bal)):.2f}",
                        "net_worth": f"{bs.net_worth:.2f}" if bs is not None else f"{Decimal(str(new_bal)):.2f}",
                    }

                if op_name == "notify_binding_revoked":
                    # Strictly idempotent & terminal-safe (RFC-0010 v2 P1-8: never errors on already-resigned links!)
                    pid = str(payload["person_id"])
                    employer_org = str(payload.get("employer_org") or "")
                    bound_role = str(payload.get("role_name") or "")
                    bid = str(payload.get("binding_id") or "")
                    links = sdk.objects(PersonEmploymentLink).where(person_id=pid).limit(50).all()
                    terminated_ids: list[str] = []
                    already_terminal = False
                    for lk in links:
                        if bid and lk.binding_id and lk.binding_id != bid:
                            continue
                        if employer_org and lk.employer_org != employer_org:
                            continue
                        if bound_role and lk.bound_role != bound_role:
                            continue
                        if lk.status == "active":
                            prev_flag = getattr(rt, "_in_inbound_revoke", False)
                            rt._in_inbound_revoke = True  # type: ignore[attr-defined]
                            try:
                                sdk.actions.invoke("PersonEmploymentLink.terminate", link_id=lk.link_id)
                            finally:
                                rt._in_inbound_revoke = prev_flag  # type: ignore[attr-defined]
                            terminated_ids.append(str(lk.link_id))
                        else:
                            already_terminal = True
                    return {"ok": True, "terminated_links": terminated_ids, "already_terminal": already_terminal}

                raise DefiniteRejectError(f"Unsupported natural_person relay operation: {op_name!r}", code="UNKNOWN_RELAY_OP")

            relay.deliver_message(msg.message_id, handler=_handle)
            handled += 1
    return handled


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
    """Build a persistent, workbench-mountable pooled runtime for ``std_natural_person``."""
    eff_inst = str(instance_id or "default").strip() or "default"
    eff_uri = str(world_uri or "").strip() or make_world_uri(natural_person.name, eff_inst)
    rt = OntologyRuntime(
        natural_person,
        db_url=db_url or brain_db_url,
        auto_dispatch=False,
        world_uri=eff_uri,
    )
    for rname, rspec in natural_person.roles.items():
        if rspec.public:
            continue
        if autonomous_roles:
            rt.bind_role(rspec.cls)
        else:
            rt.bind_human_role(rspec.cls)
    # RFC-0012 Decision 2: Natural-person private chat defaults to AI Agent proxy (switchable to human anytime)
    set_counter_default_mode(rt, PersonalReceptionRole, "ai")

    admin = Actor(actor_id="system:bootstrap", role="admin", unmasked=True)
    if rt.actors.get("human:registry_steward") is None:
        rt.actors.register(
            display_name="自然人登记管理员",
            actor_id="human:registry_steward",
            target_name="PersonRegistrySteward",
            target_kind="role",
            rls_tags={},
            by_actor=admin,
        )

    pool = PooledWorldRuntime(
        rt,
        rls_tag_key="person_id",
        subject_role="NaturalPersonRole",
        steward_role="PersonRegistrySteward",
    )
    rel_path = resolve_relay_path(relay_db_path=relay_db_path, adapter_state_dir=adapter_state_dir)
    relay = SQLiteFederationRelay(rel_path) if rel_path is not None else None

    if relay is not None:
        host_ref = WorldRef(
            world_uri=rt.world_uri,
            display_name=display_name or "标准自然人世界",
            kind="pooled_ontology",
        )
        relay.register_world(
            host_ref,
            runtime_module="openontology_stdlib.natural_person_runtime",
            db_path=rt.db_url,
            provides={
                "category": "individual",
                "instance_id": eff_inst,
                "roles": ["PersonRegistrySteward", "NaturalPersonRole"],
                "public_roles": [{"name": "PersonalReceptionRole", "label": "个人私聊与洽谈"}],
                "services": ["WorkerDirectoryInterface"],
                "agents": ["WorkerAgentInterface", "PersonalReceptionRole"],
                "events": [EVENT_TOPIC_BINDING_REVOKED],
            },
        )

    _sync_person_mirrors(rt, pool, relay)
    if relay is not None:
        process_natural_person_relay_inbox(rt, relay)

    def _publish_link_revocation(lk: Any, mode: str) -> None:
        if relay is None:
            return
        bound_uri = make_world_uri(natural_person.name, str(lk.person_id))
        emp_raw = str(lk.employer_org or "").strip()
        if emp_raw.startswith("world://"):
            host_uri = emp_raw
        elif "/" in emp_raw:
            e_onto, e_inst = emp_raw.split("/", 1)
            host_uri = make_world_uri(e_onto, e_inst)
        else:
            host_uri = make_world_uri(emp_raw, "default")
        _mode_zh = {
            "resigned": "自然人已在个人世界主动辞职离岗",
            "laid_off": "自然人世界管理员已办理停岗裁员",
            "terminated": "自然人档案已注销归档或终止聘任",
        }
        zh_reason = _mode_zh.get(mode, f"自然人侧已终止聘任（{mode}）")
        # P0-1 & P0-4: Authoritative synchronous CRL write authorized as bound_world_uri!
        relay.revoke_in_crl(
            revoker_world_uri=bound_uri,
            host_world_uri=host_uri,
            bound_world_uri=bound_uri,
            slot_name=str(lk.bound_role),
            binding_id=str(lk.binding_id or ""),
            reason=zh_reason,
        )
        relay.publish_event(
            topic=EVENT_TOPIC_BINDING_REVOKED,
            publisher_world_uri=bound_uri,
            payload={
                "bound_world_uri": bound_uri,
                "host_world_uri": host_uri,
                "person_id": str(lk.person_id),
                "employer_org": emp_raw,
                "slot_name": str(lk.bound_role),
                "binding_id": str(lk.binding_id or ""),
                "link_id": str(lk.link_id),
                "mode": mode,
            },
            event_id=f"REV-{lk.link_id}-{mode}",
        )

    def _on_commit(result: Any) -> None:
        act_name = str(getattr(result, "action", "") or getattr(result, "action_name", "") or "")
        if act_name in (
            "NaturalPersonService.register_person",
            "NaturalPerson.archive",
            "NaturalPerson.mark_insolvent",
            "NaturalPerson.rehabilitate",
        ):
            _sync_person_mirrors(rt, pool, relay)
        if act_name == "NaturalPerson.archive":
            # Archiving a natural person immediately terminates all active cross-world employment links & writes CRL
            admin_sdk = rt.osdk(Actor(actor_id="system:np_archive", role="admin", unmasked=True))
            for diff in getattr(result, "diff", ()) or ():
                if getattr(diff, "entity_type", "") == "NaturalPerson":
                    pid = str(diff.entity_id)
                    for lk in admin_sdk.objects(PersonEmploymentLink).where(person_id=pid, status="active").limit(50).all():
                        admin_sdk.actions.invoke("PersonEmploymentLink.terminate", link_id=lk.link_id)
        if (
            relay is not None
            and not getattr(rt, "_in_inbound_revoke", False)
            and act_name in ("PersonEmploymentLink.resign", "PersonEmploymentLink.lay_off", "PersonEmploymentLink.terminate")
        ):
            admin_sdk = rt.osdk(Actor(actor_id="system:np_evt", role="admin", unmasked=True))
            for diff in getattr(result, "diff", ()) or ():
                if getattr(diff, "entity_type", "") == "PersonEmploymentLink":
                    lk = admin_sdk.objects(PersonEmploymentLink).get(str(diff.entity_id))
                    if lk is not None and lk.status in ("resigned", "laid_off", "terminated"):
                        _publish_link_revocation(lk, str(lk.status))

    rt.on_commit(_on_commit)
    rt._pooled_runtime = pool  # type: ignore[attr-defined]
    rt._federation_relay = relay  # type: ignore[attr-defined]
    return rt


__all__ = [
    "EVENT_TOPIC_BINDING_REVOKED",
    "build_runtime",
    "process_natural_person_relay_inbox",
    "resolve_relay_path",
]
