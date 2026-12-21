"""Layer 1 Headless AI-FDE MCP — 5 deterministic, stateless tools for assembling & falsifying Runtimes.

Tools:
1. ``list_unbound_targets`` -- Wiring checklist of unbound Roles, ServiceInterfaces & AgentInterfaces
2. ``verify_wiring``        -- Static pre-flight gate (missing bindings, missing ops, trust mismatch)
3. ``verify_sync_adapter``  -- Offline falsification of heterogeneous bidirectional sync (brain preservation + echo suppression)
4. ``verify_push_flow``     -- Verify Post-Commit WorkItem auto-push & Clock advancement with zero polling
5. ``inspect_ledger``       -- Inspect append-only audit ledger & rejection codes
"""

from __future__ import annotations

import inspect
from datetime import timedelta
from typing import Any

from pydantic import BaseModel, Field

from ..dsl import Actor
from ..runtime import BidirectionalSyncAdapter, OntologyRuntime
from .builder_tools import ScenarioStep, _resolve_module_and_path
from .protocol import MCPServer
from ._isolated import make_isolated_handler


def _resolve_factory_and_runtime(module_path: str, factory: str = "build_runtime") -> tuple[Any, OntologyRuntime]:
    mod, _ = _resolve_module_and_path(module_path)
    fn = getattr(mod, factory, None)
    if callable(fn):
        rt = fn()
        if not isinstance(rt, OntologyRuntime):
            raise TypeError(f"{factory}() did not return an OntologyRuntime instance")
        return fn, rt
    if isinstance(fn, OntologyRuntime):
        return fn, fn
    raise ValueError(f"Module {module_path!r} does not define callable {factory!r} returning OntologyRuntime")


def _build_runtime_from_module(module_path: str, factory: str = "build_runtime") -> OntologyRuntime:
    _, rt = _resolve_factory_and_runtime(module_path, factory)
    return rt


def _inspect_factory_persistence(fn: Any) -> dict[str, bool]:
    if not callable(fn):
        return {"m0_persistence_compatible": False, "adapter_state_dir_supported": False}
    sig = inspect.signature(fn)
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
    return {
        "m0_persistence_compatible": has_var_kw or ("db_url" in sig.parameters) or ("brain_db_url" in sig.parameters),
        "adapter_state_dir_supported": has_var_kw or ("adapter_state_dir" in sig.parameters),
    }


# -- Tool Input Schemas ----------------------------------------------------
class RuntimeRefParams(BaseModel):
    runtime_module: str = Field(description="Python module name or path to .py file assembling OntologyRuntime")
    factory: str = Field(default="build_runtime", description="Zero-arg factory returning a fresh OntologyRuntime")


class VerifyWiringParams(RuntimeRefParams):
    require_all_roles: bool = True
    require_all_services: bool = True
    require_all_agents: bool = True


class VerifySyncAdapterParams(RuntimeRefParams):
    service_name: str = Field(description="Registered ServiceInterface name bound to a BidirectionalSyncAdapter")
    sample_rows: list[dict[str, Any]] = Field(description="Sample rows from the legacy external system")
    external_id_field: str = Field(description="Primary key column name in external sample rows")


class VerifyPushFlowParams(RuntimeRefParams):
    steps: list[ScenarioStep]
    advance_clock_seconds: int = Field(default=0, ge=0, description="Optional seconds to advance Runtime Clock")
    advance_hours: float = Field(default=0.0, ge=0.0, description="Optional hours alias to advance Runtime Clock")
    allow_dispatch_failures: bool = Field(
        default=False,
        description="Set True only when intentionally testing 503/downstream dispatch failures",
    )


class InspectLedgerParams(RuntimeRefParams):
    steps: list[ScenarioStep] = Field(default_factory=list, description="Optional steps to run before reading ledger")
    limit: int = Field(default=50, ge=1, le=500)


# -- Deterministic Tool Implementations ------------------------------------
def list_unbound_targets(runtime_module: str, factory: str = "build_runtime") -> dict[str, Any]:
    fn, rt = _resolve_factory_and_runtime(runtime_module, factory)
    try:
        unbound = rt.unbound_targets()
        total = sum(len(v) for v in unbound.values())
        persist = _inspect_factory_persistence(fn)
        return {"unbound": unbound, "unbound_count": total, "ready": total == 0, **persist}
    finally:
        rt.close()


def verify_wiring(
    runtime_module: str,
    factory: str = "build_runtime",
    require_all_roles: bool = True,
    require_all_services: bool = True,
    require_all_agents: bool = True,
) -> dict[str, Any]:
    from ..errors import GovernanceViolationError

    fn, rt = _resolve_factory_and_runtime(runtime_module, factory)
    try:
        persist = _inspect_factory_persistence(fn)
        try:
            res = rt.verify_wiring(
                require_all_roles=require_all_roles,
                require_all_services=require_all_services,
                require_all_agents=require_all_agents,
            )
        except GovernanceViolationError as exc:
            # Non-short-circuit preflight diagnostic: surface persistence signature check alongside missing bindings
            msg = str(exc)
            if not persist["m0_persistence_compatible"]:
                msg += "; Persistence incompatible: factory lacks 'db_url' parameter (m0_persistence_compatible=False)"
            if not persist["adapter_state_dir_supported"]:
                msg += "; adapter_state_dir_supported=False"
            raise GovernanceViolationError(msg, code=exc.code) from exc
        res.update(persist)
        checks = [
            {"code": "BINDINGS_COMPLETE", "passed": True, "severity": "P0"},
            {
                "code": "M0_PERSISTENCE_SIGNATURE",
                "passed": persist["m0_persistence_compatible"],
                "severity": "P1",
                "message": "factory accepts db_url" if persist["m0_persistence_compatible"] else "factory missing db_url parameter",
            },
            {
                "code": "ADAPTER_STATE_DIR_SIGNATURE",
                "passed": persist["adapter_state_dir_supported"],
                "severity": "P2",
            },
        ]
        gw = getattr(rt, "gateway", None)
        if gw is not None and hasattr(gw, "_resolve_safe_actor"):
            checks.append(
                {
                    "code": "GATEWAY_ATTACHED",
                    "passed": True,
                    "severity": "P1",
                    "message": "RuntimeGateway attached to runtime",
                }
            )
        res["checks"] = checks
        return res
    finally:
        rt.close()


def verify_sync_adapter(
    runtime_module: str,
    service_name: str,
    sample_rows: list[dict[str, Any]],
    external_id_field: str,
    factory: str = "build_runtime",
) -> dict[str, Any]:
    rt = _build_runtime_from_module(runtime_module, factory)
    try:
        adapter = rt.get_binding(service_name)
        if not isinstance(adapter, BidirectionalSyncAdapter):
            raise TypeError(
                f"Binding for {service_name!r} is {type(adapter).__name__}, expected BidirectionalSyncAdapter"
            )

        # Pass 1: Initial uplink sync
        r1 = adapter.sync_from_external(rt, sample_rows, external_id_field=external_id_field)
        # Pass 2: Immediate replay of identical snapshot -> MUST skip 100% of valid rows (idempotence & echo suppression)
        r2 = adapter.sync_from_external(rt, sample_rows, external_id_field=external_id_field)

        valid_count = len(sample_rows) - r1.dead_lettered
        idempotent_ok = (r2.pushed_to_brain == 0) and (r2.skipped_echo_or_unchanged == valid_count)
        return {
            "passed": idempotent_ok and r1.pushed_to_brain == valid_count and valid_count > 0,
            "initial_pushed": r1.pushed_to_brain,
            "dead_lettered": r1.dead_lettered,
            "failed_rows": list(r1.failed_rows),
            "replay_pushed": r2.pushed_to_brain,
            "replay_skipped": r2.skipped_echo_or_unchanged,
            "idempotent_echo_suppression_ok": idempotent_ok,
            "deltas": r1.deltas,
        }
    finally:
        rt.close()


def verify_push_flow(
    runtime_module: str,
    steps: list[ScenarioStep],
    advance_clock_seconds: int = 0,
    advance_hours: float = 0.0,
    allow_dispatch_failures: bool = False,
    factory: str = "build_runtime",
) -> dict[str, Any]:
    rt = _build_runtime_from_module(runtime_module, factory)
    try:
        outcomes: list[dict[str, Any]] = []
        for idx, step in enumerate(steps):
            actor = Actor(
                actor_id=step.actor_id,
                role=step.role,
                rls_tags=step.rls_tags,
                unmasked=step.unmasked,
            )
            sdk = rt.osdk(actor)
            try:
                res = sdk.actions.invoke(step.action, **step.params)
                outcomes.append({"step": idx, "ok": True, "result": res.model_dump(mode="json")})
            except Exception as exc:
                msg = str(exc.args[0]) if isinstance(exc, KeyError) and exc.args else str(exc)
                outcomes.append(
                    {
                        "step": idx,
                        "ok": False,
                        "error_code": getattr(exc, "code", type(exc).__name__),
                        "message": msg,
                    }
                )
                break

        all_steps_ok = all(o["ok"] for o in outcomes)
        eff_advance_secs = int(advance_clock_seconds) + int(round(float(advance_hours) * 3600))
        clock_fired: list[dict[str, Any]] = []
        clock_ticks_total = 0
        # Fail-fast: do NOT spin virtual clock on an empty/broken world if prerequisite steps failed
        if all_steps_ok and eff_advance_secs > 0:
            target_t = rt.clock.now + timedelta(seconds=eff_advance_secs)
            for res in rt.clock.advance_to(target_t):
                clock_ticks_total += 1
                entry = res.model_dump(mode="json")
                if not entry.get("virtual_time"):
                    entry["virtual_time"] = rt.clock.now.isoformat()
                # Compact empty no-op heartbeats when many ticks fire, preserving all effective/mutating ticks
                if entry.get("diff") or entry.get("status") != "COMMITTED" or clock_ticks_total <= 5:
                    clock_fired.append(entry)

        # Surface post-dispatch final states & receipts for every dispatched WorkItem so callers
        # can immediately spot silent adapter REJECTED vs COMPLETED outcomes.
        admin_sdk = rt.osdk(Actor(actor_id="__fde_verify__", role="admin", unmasked=True))
        seen_wi: set[str] = set()
        dispatched_work_items: list[dict[str, Any]] = []
        for entry in rt.dispatch_log:
            wi_id = str(entry.get("item_id") or "")
            if not wi_id or wi_id in seen_wi:
                continue
            seen_wi.add(wi_id)
            wi = admin_sdk.work_items.get(wi_id)
            if wi is not None:
                d = wi.to_dict()
                dispatched_work_items.append(
                    {
                        "item_id": wi_id,
                        "to_target": d.get("to_target"),
                        "operation": d.get("operation"),
                        "status": d.get("status"),
                        "resolution": d.get("resolution"),
                        "result_payload": d.get("result_payload"),
                    }
                )

        failed_dispatches = [d for d in rt.dispatch_log if d.get("status") == "FAILED"]
        outbox_recs = rt.outbox_records(mode="async_outbox", limit=500)
        failed_outbox = [o for o in outbox_recs if o.get("status") in ("FAILED", "DEAD_LETTER")]
        dispatches_ok = allow_dispatch_failures or (len(failed_dispatches) == 0 and len(failed_outbox) == 0)
        return {
            "passed": all_steps_ok and dispatches_ok,
            "all_steps_ok": all_steps_ok,
            "dispatches_ok": dispatches_ok,
            "failed_dispatches": failed_dispatches,
            "failed_outbox": failed_outbox,
            "outbox_records": outbox_recs,
            "clock_now": rt.clock.now.isoformat(),
            "clock_ticks_total": clock_ticks_total,
            "steps": outcomes,
            "dispatch_log": list(rt.dispatch_log),
            "outbox_log": list(rt.outbox_log),
            "dispatched_work_items": dispatched_work_items,
            "clock_fired": clock_fired,
        }
    finally:
        rt.close()


def inspect_ledger(
    runtime_module: str,
    steps: list[ScenarioStep] | None = None,
    limit: int = 50,
    factory: str = "build_runtime",
) -> dict[str, Any]:
    rt = _build_runtime_from_module(runtime_module, factory)
    try:
        step_outcomes: list[dict[str, Any]] = []
        for idx, step in enumerate(steps or []):
            actor = Actor(
                actor_id=step.actor_id,
                role=step.role,
                rls_tags=step.rls_tags,
                unmasked=step.unmasked,
            )
            try:
                res = rt.osdk(actor).actions.invoke(step.action, **step.params)
                step_outcomes.append({"step": idx, "action": step.action, "ok": True, "status": res.status})
            except Exception as exc:
                step_outcomes.append(
                    {
                        "step": idx,
                        "action": step.action,
                        "ok": False,
                        "error_code": getattr(exc, "code", type(exc).__name__),
                        "message": str(exc),
                    }
                )
        entries = rt.ledger(limit=limit)
        return {"count": len(entries), "entries": entries, "step_outcomes": step_outcomes}
    finally:
        rt.close()


def create_fde_mcp_server(*, isolated: bool = True) -> MCPServer:
    """Create the 5-tool headless AI-FDE MCP server (fresh-subprocess isolated by default)."""
    srv = MCPServer("openontology-fde-mcp")
    mod_name = __name__
    srv.register(
        "list_unbound_targets",
        description="List all PIM Roles, ServiceInterfaces, and AgentInterfaces not yet bound in Runtime.",
        params_model=RuntimeRefParams,
        handler=make_isolated_handler(mod_name, "list_unbound_targets", RuntimeRefParams) if isolated else list_unbound_targets,
    )
    srv.register(
        "verify_wiring",
        description="Run static pre-flight wiring verification (missing bindings, missing ops, trust boundary).",
        params_model=VerifyWiringParams,
        handler=make_isolated_handler(mod_name, "verify_wiring", VerifyWiringParams) if isolated else verify_wiring,
    )
    srv.register(
        "verify_sync_adapter",
        description="Offline falsification of a BidirectionalSyncAdapter (field diff + echo suppression idempotence).",
        params_model=VerifySyncAdapterParams,
        handler=make_isolated_handler(mod_name, "verify_sync_adapter", VerifySyncAdapterParams) if isolated else verify_sync_adapter,
    )
    srv.register(
        "verify_push_flow",
        description="Verify Post-Commit WorkItem auto-push dispatch and Clock deadlines with zero polling.",
        params_model=VerifyPushFlowParams,
        handler=make_isolated_handler(mod_name, "verify_push_flow", VerifyPushFlowParams) if isolated else verify_push_flow,
    )
    srv.register(
        "inspect_ledger",
        description="Read append-only action audit ledger entries and rejection codes.",
        params_model=InspectLedgerParams,
        handler=make_isolated_handler(mod_name, "inspect_ledger", InspectLedgerParams) if isolated else inspect_ledger,
    )
    return srv
