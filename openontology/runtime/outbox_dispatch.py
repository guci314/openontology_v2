"""Post-Commit Outbox, Webhook, and WorkItem Push Dispatch Engine (Layer B · Runtime PSM).

Extracted from ``engine.py`` to keep the core runtime engine concise and modular while
preserving 100% identical transactional guarantees, RLS/masking redaction, lease recovery,
dead-letter escalation, and idempotent webhook receipts.
"""

from __future__ import annotations

import json
import uuid
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Mapping

from sqlalchemy import and_, or_, select
from sqlalchemy.exc import IntegrityError

from ..dsl import Actor
from ..errors import GovernanceViolationError, InvariantError, NotFoundError, PermissionDeniedError
from .security import (
    collect_masked_fields,
    collect_sensitive_values,
    json_safe as _json_safe,
    redact_masked_data,
    rls_scope_matches,
    sanitize_error_message,
)
from .sync_rules import (
    on_sync_outbox_acknowledged,
    on_sync_outbox_failed,
    on_sync_outbox_requeued,
)

if TYPE_CHECKING:
    from .engine import OntologyRuntime

# Internal ContextVar carrying authenticated webhook gateway context (cannot be spoofed via **kwargs)
WEBHOOK_DISPATCH_CTX_VAR: ContextVar[tuple[bool, tuple[str, str, str] | None]] = ContextVar(
    "oo_webhook_dispatch_ctx", default=(False, None)
)


def dispatch_service_outbox(
    rt: "OntologyRuntime",
    ob_rec: Mapping[str, Any],
    *,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Post-Commit dispatcher for symbolic ``ServiceOutbox`` records (OpenAPI 3.1 outbound writes)."""
    call_id = str(ob_rec["call_id"])
    target = str(ob_rec["target"])
    operation = str(ob_rec["operation"])
    params = dict(ob_rec.get("params") or {})
    dead_letter_role = str(ob_rec.get("dead_letter_role") or "")
    max_retries = max(1, int(ob_rec.get("max_retries", 3)))
    rls_tags = dict(ob_rec.get("rls_tags") or {})
    adapter = rt._sync_channels.get(target) or rt._bindings.get(target)
    ts = rt.clock.now
    if adapter is None:
        entry = {
            "call_id": call_id,
            "run_id": run_id,
            "target": target,
            "operation": operation,
            "status": "PENDING",
            "reason": "unbound_service",
            "timestamp": ts.isoformat(),
        }
        rt.outbox_log.append(entry)
        return entry

    def _claim_outbox(conn: Any) -> tuple[dict[str, Any] | None, int, dict[str, str]]:
        row = conn.execute(
            select(rt._outbox_tbl).where(rt._outbox_tbl.c.call_id == call_id)
        ).mappings().first()
        lease_expired = bool(
            row is not None
            and row["status"] == "DISPATCHED"
            and row.get("lease_until") is not None
            and (
                row["lease_until"].replace(tzinfo=timezone.utc)
                if isinstance(row["lease_until"], datetime) and row["lease_until"].tzinfo is None
                else row["lease_until"]
            )
            <= ts
        )
        if row is None or (row["status"] in ("ACKNOWLEDGED", "COMPLETED", "DEAD_LETTER")) or (
            row["status"] == "DISPATCHED" and not lease_expired
        ):
            return (
                {
                    "call_id": call_id,
                    "target": target,
                    "operation": operation,
                    "status": str(row["status"]) if row else "MISSING",
                },
                0,
                rls_tags,
            )
        eff_rls = dict(rls_tags)
        if not eff_rls and row.get("rls_tags_json"):
            try:
                loaded_rls = json.loads(str(row["rls_tags_json"]))
                if isinstance(loaded_rls, dict):
                    eff_rls = {str(k): str(v) for k, v in loaded_rls.items()}
            except Exception:
                pass
        next_attempts = int(row.get("attempts") or 0) + 1
        lease_until = ts + timedelta(seconds=300)
        allowed_from = ("PENDING", "FAILED", "DISPATCHED") if lease_expired else ("PENDING", "FAILED")
        upd_res = conn.execute(
            rt._outbox_tbl.update()
            .where(
                rt._outbox_tbl.c.call_id == call_id,
                rt._outbox_tbl.c.status.in_(allowed_from),
            )
            .values(status="DISPATCHED", attempts=next_attempts, lease_until=lease_until, updated_at=ts)
        )
        if (upd_res.rowcount or 0) != 1:
            return (
                {
                    "call_id": call_id,
                    "target": target,
                    "operation": operation,
                    "status": "ALREADY_CLAIMED",
                },
                0,
                eff_rls,
            )
        return None, next_attempts, eff_rls

    short_circuit, attempts, rls_tags = rt._run_write_tx(_claim_outbox)
    if short_circuit is not None:
        return short_circuit

    by_ent, all_masked = collect_masked_fields(rt.ontology)
    sens_vals = collect_sensitive_values(params, all_masked) | rt._collect_stored_masked_values()
    from .adapters import SandboxAdapterGuard

    # Isolate external side-effect call from local DB ACK commit so transient SQLite lock contention
    # NEVER marks an already-succeeded external call as FAILED!
    try:
        if isinstance(adapter, SandboxAdapterGuard):
            raw_out = adapter.invoke_sync(
                operation,
                params,
                idempotency_key=call_id,
                dispatch_mode="service_outbox",
                rls_tags=rls_tags,
                origin=str(ob_rec.get("origin") or "domain_commitment"),
                masked_keys=all_masked,
                sensitive_values=sens_vals,
            )
        else:
            raw_out = adapter.invoke_sync(operation, params, idempotency_key=call_id)
    except Exception as exc:
        err_code = str(getattr(exc, "code", type(exc).__name__))
        safe_err = sanitize_error_message(str(exc), sensitive_values=sens_vals)
        is_dead = attempts >= max_retries
        new_status = "DEAD_LETTER" if is_dead else "FAILED"

        def _commit_failure(conn: Any) -> None:
            conn.execute(
                rt._outbox_tbl.update()
                .where(rt._outbox_tbl.c.call_id == call_id)
                .values(
                    status=new_status,
                    error_code=err_code,
                    error_message=safe_err,
                    lease_until=None,
                    updated_at=rt.clock.now,
                )
            )
            on_sync_outbox_failed(rt, ob_rec, new_status=new_status, safe_error=safe_err, conn=conn)

        rt._run_write_tx(_commit_failure, max_retries=12)
        entry = {
            "call_id": call_id,
            "run_id": run_id,
            "target": target,
            "operation": operation,
            "status": new_status,
            "attempts": attempts,
            "max_retries": max_retries,
            "error_code": err_code,
            "error_message": safe_err,
            "timestamp": rt.clock.now.isoformat(),
        }
        rt.outbox_log.append(entry)
        if is_dead and dead_letter_role and dead_letter_role in rt.ontology.roles:
            safe_params = redact_masked_data(
                params,
                masked_keys=all_masked,
                by_entity=by_ent,
                sensitive_values=sens_vals,
                match_sensitive_tokens=True,
            )
            alert_item_id = f"DLQ-{uuid.uuid4().hex[:10].upper()}"
            alert_snap = rt._create_inbound_work_item(
                actor=Actor(actor_id="system:service_outbox", role="ServiceOutbox", rls_tags=rls_tags),
                target_role=dead_letter_role,
                operation="outbox_dead_letter",
                summary=f"外部系统异步同步死信告警：{target}.{operation}（{err_code}）",
                payload={
                    "call_id": call_id,
                    "target": target,
                    "operation": operation,
                    "params": safe_params,
                    "attempts": attempts,
                    "error_code": err_code,
                    "error_message": safe_err,
                },
                rls_tags=rls_tags,
                auto_push=rt.auto_dispatch,
                item_id=alert_item_id,
            )
            entry["dead_letter_work_item_id"] = alert_snap["item_id"]
        return entry

    serialized = _json_safe(raw_out)
    res_payload = serialized if isinstance(serialized, dict) else {"value": serialized}

    def _commit_ack(conn: Any) -> None:
        conn.execute(
            rt._outbox_tbl.update()
            .where(rt._outbox_tbl.c.call_id == call_id)
            .values(
                status="ACKNOWLEDGED",
                result_json=json.dumps(res_payload, ensure_ascii=False),
                error_code=None,
                error_message=None,
                lease_until=None,
                updated_at=rt.clock.now,
            )
        )
        on_sync_outbox_acknowledged(
            rt,
            ob_rec,
            raw_out,
            is_sandbox_intercepted=isinstance(adapter, SandboxAdapterGuard),
            conn=conn,
        )

    rt._run_write_tx(_commit_ack, max_retries=12)
    entry = {
        "call_id": call_id,
        "run_id": run_id,
        "target": target,
        "operation": operation,
        "status": "ACKNOWLEDGED",
        "attempts": attempts,
        "result": redact_masked_data(
            serialized,
            masked_keys=all_masked,
            by_entity=by_ent,
            sensitive_values=sens_vals,
            match_sensitive_tokens=True,
        ),
        "timestamp": rt.clock.now.isoformat(),
    }
    rt.outbox_log.append(entry)
    return entry


def outbox_records(
    rt: "OntologyRuntime",
    *,
    status: str | None = None,
    target: str | None = None,
    mode: str | None = "async_outbox",
    limit: int = 100,
    actor: Actor | None = None,
    unmasked: bool = False,
) -> list[dict[str, Any]]:
    """Inspect persisted ``ontology_outbox`` records (RLS-filtered & masked-redacted)."""
    stmt = select(rt._outbox_tbl).order_by(rt._outbox_tbl.c.created_at.desc())
    if mode is not None:
        stmt = stmt.where(rt._outbox_tbl.c.mode == mode)
    if status is not None:
        stmt = stmt.where(rt._outbox_tbl.c.status == status)
    if target is not None:
        stmt = stmt.where(rt._outbox_tbl.c.target == target)
    if actor is None or actor.role == "admin":
        stmt = stmt.limit(limit)
    with rt.engine.connect() as conn:
        rows = conn.execute(stmt).mappings().all()

    eff_unmasked = bool(unmasked or (actor is not None and actor.unmasked))
    by_ent, all_masked = collect_masked_fields(rt.ontology)
    stored_sens = rt._collect_stored_masked_values() if (not eff_unmasked and rows and all_masked) else set()
    out: list[dict[str, Any]] = []
    for r in rows:
        origin_val = str(r.get("origin") or "domain_commitment")
        if actor is not None and actor.role != "admin" and origin_val == "psm_sync":
            continue
        rls_t = json.loads(r["rls_tags_json"]) if r.get("rls_tags_json") else {}
        if actor is not None and actor.role != "admin" and not rls_scope_matches(actor, rls_t):
            continue
        p_val = json.loads(r["params_json"]) if r["params_json"] else {}
        res_val = json.loads(r["result_json"]) if r["result_json"] else {}
        err_msg = r["error_message"]
        if not eff_unmasked:
            sens = collect_sensitive_values(p_val, all_masked) | stored_sens
            p_val = redact_masked_data(
                p_val, masked_keys=all_masked, by_entity=by_ent, sensitive_values=sens, match_sensitive_tokens=True
            )
            res_val = redact_masked_data(
                res_val, masked_keys=all_masked, by_entity=by_ent, sensitive_values=sens, match_sensitive_tokens=True
            )
            if err_msg:
                err_msg = sanitize_error_message(str(err_msg), sensitive_values=sens)
        out.append(
            {
                "call_id": r["call_id"],
                "actor_id": r["actor_id"],
                "actor_role": r["actor_role"],
                "target": r["target"],
                "operation": r["operation"],
                "params": p_val,
                "status": r["status"],
                "result": res_val,
                "error_code": r["error_code"],
                "error_message": err_msg,
                "mode": r.get("mode", "sync"),
                "origin": origin_val,
                "attempts": int(r.get("attempts") or 0),
                "max_retries": int(r.get("max_retries") or 3),
                "dead_letter_role": r.get("dead_letter_role") or "",
                "rls_tags": rls_t,
                "created_at": r["created_at"].isoformat() if hasattr(r["created_at"], "isoformat") else str(r["created_at"]),
                "updated_at": r["updated_at"].isoformat() if hasattr(r["updated_at"], "isoformat") else str(r["updated_at"]),
            }
        )
        if len(out) >= limit:
            break
    return out


def requeue_outbox(
    rt: "OntologyRuntime",
    call_id: str,
    *,
    actor: Actor | None = None,
    reset_attempts: bool = True,
    dispatch: bool = False,
) -> dict[str, Any]:
    """Requeue a ``DEAD_LETTER``, ``FAILED``, or stale ``DISPATCHED`` outbox command back to ``PENDING``."""
    if actor is not None:
        rt._enforce_registered_actor(actor)
    def _apply_requeue(conn: Any) -> tuple[dict[str, Any], int]:
        row = conn.execute(
            select(rt._outbox_tbl).where(rt._outbox_tbl.c.call_id == str(call_id))
        ).mappings().first()
        if row is None:
            raise NotFoundError(f"Outbox record {call_id!r} not found", code="OUTBOX_NOT_FOUND")
        rls_t = json.loads(row["rls_tags_json"]) if row.get("rls_tags_json") else {}
        if actor is not None and actor.role != "admin" and not rls_scope_matches(actor, rls_t):
            raise PermissionDeniedError(
                f"Actor {actor.actor_id!r} cannot requeue outbox {call_id!r} outside RLS scope",
                code="RLS_WRITE_FORBIDDEN",
            )
        if row["status"] in ("ACKNOWLEDGED", "COMPLETED"):
            raise InvariantError(
                f"Outbox record {call_id!r} is already {row['status']!r}",
                code="OUTBOX_ALREADY_ACKNOWLEDGED",
            )
        updates: dict[str, Any] = {
            "status": "PENDING",
            "error_code": None,
            "error_message": None,
            "lease_until": None,
            "updated_at": rt.clock.now,
        }
        if reset_attempts:
            updates["attempts"] = 0
        conn.execute(
            rt._outbox_tbl.update().where(rt._outbox_tbl.c.call_id == str(call_id)).values(**updates)
        )
        rec_out = {
            "call_id": row["call_id"],
            "target": row["target"],
            "operation": row["operation"],
            "params": json.loads(row["params_json"]) if row["params_json"] else {},
            "dead_letter_role": row.get("dead_letter_role") or "",
            "max_retries": int(row.get("max_retries") or 3),
            "rls_tags": rls_t,
            "origin": row.get("origin") or "domain_commitment",
            "source_entity_type": row.get("source_entity_type"),
            "source_entity_id": row.get("source_entity_id"),
            "sync_rule_id": row.get("sync_rule_id"),
        }
        on_sync_outbox_requeued(rt, conn, rec_out)
        return rec_out, int(row.get("attempts") or 0)

    rec, prev_attempts = rt._run_write_tx(_apply_requeue)
    if dispatch:
        return rt._dispatch_service_outbox(rec)
    return {"call_id": str(call_id), "status": "PENDING", "attempts": 0 if reset_attempts else prev_attempts}


def dispatch_pending_outbox(
    rt: "OntologyRuntime",
    target: type | str | None = None,
    *,
    limit: int = 500,
) -> list[dict[str, Any]]:
    """Dispatch eligible ``PENDING``/``FAILED`` (and lease-expired ``DISPATCHED``) outbox records."""
    tname = target.__name__ if isinstance(target, type) else target
    now = rt.clock.now
    stmt = (
        select(rt._outbox_tbl)
        .where(
            rt._outbox_tbl.c.mode == "async_outbox",
            or_(
                rt._outbox_tbl.c.status.in_(("PENDING", "FAILED")),
                and_(
                    rt._outbox_tbl.c.status == "DISPATCHED",
                    rt._outbox_tbl.c.lease_until.is_not(None),
                    rt._outbox_tbl.c.lease_until <= now,
                ),
            ),
        )
        .order_by(rt._outbox_tbl.c.attempts.asc(), rt._outbox_tbl.c.created_at.asc())
    )
    if tname is not None:
        stmt = stmt.where(rt._outbox_tbl.c.target == tname)
    if limit > 0:
        stmt = stmt.limit(limit)
    with rt.engine.connect() as conn:
        rows = conn.execute(stmt).mappings().all()
    results: list[dict[str, Any]] = []
    for r in rows:
        rec = {
            "call_id": r["call_id"],
            "target": r["target"],
            "operation": r["operation"],
            "params": json.loads(r["params_json"]) if r["params_json"] else {},
            "dead_letter_role": r.get("dead_letter_role") or "",
            "max_retries": int(r.get("max_retries") or 3),
            "rls_tags": json.loads(r["rls_tags_json"]) if r.get("rls_tags_json") else {},
            "origin": r.get("origin") or "domain_commitment",
            "source_entity_type": r.get("source_entity_type"),
            "source_entity_id": r.get("source_entity_id"),
            "sync_rule_id": r.get("sync_rule_id"),
        }
        results.append(rt._dispatch_service_outbox(rec))
    return results


def extract_webhook_idempotency_value(field_path: str, params: Mapping[str, Any]) -> Any:
    if field_path in params:
        return params[field_path]
    if "." in field_path:
        cur: Any = params
        for part in field_path.split("."):
            if isinstance(cur, Mapping) and part in cur:
                cur = cur[part]
            elif hasattr(cur, part):
                cur = getattr(cur, part)
            else:
                return None
        return cur
    if len(params) == 1:
        only_val = next(iter(params.values()))
        if isinstance(only_val, Mapping) and field_path in only_val:
            return only_val[field_path]
        if hasattr(only_val, field_path):
            return getattr(only_val, field_path)
    return None


def deliver_webhook(
    rt: "OntologyRuntime",
    actor: Actor,
    service_name: str,
    webhook_name: str,
    *,
    idempotency_key: str | None = None,
    params: Mapping[str, Any],
) -> tuple[Any, str | None, bool]:
    """Atomically execute a public ``Service.@webhook`` and record its receipt inside the same DB transaction."""
    svc_spec = rt.ontology.services.get(service_name)
    if svc_spec is None:
        raise NotFoundError(f"Unknown Service {service_name!r}", code="UNKNOWN_SERVICE")
    op_spec = svc_spec.operations.get(webhook_name)
    if op_spec is None or not op_spec.is_webhook:
        raise NotFoundError(f"Unknown webhook {service_name}.{webhook_name}", code="UNKNOWN_WEBHOOK")

    ns_prefix = f"{service_name}.{webhook_name}:"
    eff_key: str | None = None
    if idempotency_key and str(idempotency_key).strip():
        raw_ik = str(idempotency_key).strip()
        eff_key = raw_ik if raw_ik.startswith(ns_prefix) else f"{ns_prefix}{raw_ik}"
    elif op_spec.idempotency_field:
        raw_k = extract_webhook_idempotency_value(op_spec.idempotency_field, params)
        if raw_k is not None and str(raw_k).strip():
            eff_key = f"{ns_prefix}{raw_k}"

    if eff_key:
        with rt.engine.connect() as conn:
            existing = conn.execute(
                select(rt._webhook_tbl).where(rt._webhook_tbl.c.webhook_key == eff_key)
            ).mappings().first()
        if existing is not None:
            stored = json.loads(existing["result_json"]) if existing["result_json"] else {}
            val = stored.get("value", stored) if isinstance(stored, dict) and list(stored.keys()) == ["value"] else stored
            return val, str(existing["run_id"]), True

    wh_tuple = (eff_key, service_name, webhook_name) if eff_key else None
    wh_tok = WEBHOOK_DISPATCH_CTX_VAR.set((True, wh_tuple))
    try:
        act_res = rt.execute(
            actor,
            op_spec.full_name,
            **dict(params),
        )
        return act_res.return_value, act_res.run_id, False
    except IntegrityError:
        if eff_key:
            with rt.engine.connect() as conn:
                existing = conn.execute(
                    select(rt._webhook_tbl).where(rt._webhook_tbl.c.webhook_key == eff_key)
                ).mappings().first()
            if existing is not None:
                stored = json.loads(existing["result_json"]) if existing["result_json"] else {}
                val = stored.get("value", stored) if isinstance(stored, dict) and list(stored.keys()) == ["value"] else stored
                return val, str(existing["run_id"]), True
        raise
    finally:
        WEBHOOK_DISPATCH_CTX_VAR.reset(wh_tok)


def push_work_item_with_status(
    rt: "OntologyRuntime",
    item_dict: dict[str, Any],
    *,
    dispatch_depth_var: ContextVar[int],
    run_id: str | None = None,
) -> tuple[bool, str, Any]:
    """Push one WorkItem and return thread-safe ``(delivered, error_message, result)``."""
    target = str(item_dict.get("to_target") or "")
    handler = rt._bindings.get(target)
    if handler is None:
        return True, "", None
    if dispatch_depth_var.get() >= rt._max_dispatch_depth:
        raise GovernanceViolationError(
            f"WorkItem dispatch recursion limit ({rt._max_dispatch_depth}) exceeded for {target!r}",
            code="DISPATCH_DEPTH_EXCEEDED",
        )
    d_tok = dispatch_depth_var.set(dispatch_depth_var.get() + 1)
    ts = rt.clock.now.isoformat()
    try:
        out = handler.handle_work_item(rt, item_dict)
        rt.dispatch_log.append(
            {
                "item_id": item_dict["item_id"],
                "run_id": run_id,
                "to_target": target,
                "operation": item_dict.get("operation", ""),
                "handler": type(handler).__name__,
                "status": "DELIVERED",
                "timestamp": ts,
            }
        )
        return True, "", out
    except GovernanceViolationError as gexc:
        if getattr(gexc, "code", "") == "DISPATCH_DEPTH_EXCEEDED":
            raise
        err_msg = sanitize_error_message(str(gexc))
        rec = {
            "item_id": item_dict["item_id"],
            "run_id": run_id,
            "to_target": target,
            "operation": item_dict.get("operation", ""),
            "handler": type(handler).__name__,
            "status": "FAILED",
            "error_type": type(gexc).__name__,
            "error_code": str(getattr(gexc, "code", type(gexc).__name__)),
            "error_message": err_msg,
            "retryable": False,
            "timestamp": ts,
        }
        rt.dispatch_log.append(rec)
        rt.failed_dispatches.append(rec)
        return False, err_msg, None
    except Exception as exc:
        err_msg = sanitize_error_message(str(exc))
        rec = {
            "item_id": item_dict["item_id"],
            "run_id": run_id,
            "to_target": target,
            "operation": item_dict.get("operation", ""),
            "handler": type(handler).__name__,
            "status": "FAILED",
            "error_type": type(exc).__name__,
            "error_code": str(getattr(exc, "code", type(exc).__name__)),
            "error_message": err_msg,
            "retryable": True,
            "timestamp": ts,
        }
        rt.dispatch_log.append(rec)
        rt.failed_dispatches.append(rec)
        return False, err_msg, None
    finally:
        dispatch_depth_var.reset(d_tok)


def push_work_item(
    rt: "OntologyRuntime",
    item_dict: dict[str, Any],
    *,
    dispatch_depth_var: ContextVar[int],
    run_id: str | None = None,
) -> Any:
    _ok, _err, out = push_work_item_with_status(
        rt, item_dict, dispatch_depth_var=dispatch_depth_var, run_id=run_id
    )
    return out


def dispatch_pending(rt: "OntologyRuntime", target: type | str | None = None) -> list[dict[str, Any]]:
    """Replay any unconsumed OPEN WorkItems (useful after restart or when auto_dispatch=False)."""
    admin_sdk = rt.osdk(Actor(actor_id="__dispatcher__", role="admin", unmasked=True))
    target_name = target.__name__ if isinstance(target, type) else target
    items = admin_sdk.work_items.open(to_target=target_name)
    dispatched: list[dict[str, Any]] = []
    for item in items:
        d = item.to_dict()
        if rt._bindings.get(str(d.get("to_target") or "")) is not None:
            rt._push_work_item(d)
            dispatched.append(d)
    return dispatched


def retry_failed_dispatches(
    rt: "OntologyRuntime",
    *,
    include_persisted_in_progress: bool = True,
) -> list[dict[str, Any]]:
    """Idempotently replay retryable FAILED Post-Commit WorkItem dispatches once downstream recovers."""
    admin_sdk = rt.osdk(Actor(actor_id="__dispatcher__", role="admin", unmasked=True))
    pending_failures = [rec for rec in rt.failed_dispatches if rec.get("retryable")]
    still_failed: list[dict[str, Any]] = [rec for rec in rt.failed_dispatches if not rec.get("retryable")]
    replayed: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    candidates: list[tuple[str, str | None]] = [
        (str(rec.get("item_id") or ""), rec.get("run_id"))
        for rec in pending_failures
        if rec.get("item_id")
    ]
    if include_persisted_in_progress:
        for item in admin_sdk.work_items.active():
            d = item.to_dict()
            wi_id = str(d.get("item_id") or "")
            tgt = str(d.get("to_target") or "")
            if (
                wi_id
                and d.get("status") == "IN_PROGRESS"
                and tgt in rt.ontology.service_interfaces
                and tgt in rt._bindings
            ):
                candidates.append((wi_id, None))

    for wi_id, orig_run_id in candidates:
        if not wi_id or wi_id in seen_ids:
            continue
        seen_ids.add(wi_id)
        wi = admin_sdk.work_items.get(wi_id)
        if wi is None:
            continue
        d = wi.to_dict()
        if d.get("status") not in ("OPEN", "IN_PROGRESS"):
            continue
        before_n = len(rt.dispatch_log)
        rt._push_work_item(d, run_id=orig_run_id)
        new_entries = rt.dispatch_log[before_n:]
        if new_entries and new_entries[-1].get("status") == "DELIVERED":
            replayed.append(new_entries[-1])
        elif new_entries:
            still_failed.append(new_entries[-1])
    rt.failed_dispatches = still_failed
    return replayed
