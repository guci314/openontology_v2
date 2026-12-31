"""Persistent Concurrent WorkItem Fan-out & Quorum Barrier Engine (RFC-0013 Phase 1).

Hardened guarantees:
1. ``ontology_work_dispatch`` durable queue with PostgreSQL ``FOR UPDATE SKIP LOCKED`` + strict
   CAS updates (zero double-claim across multi-node clusters) and terminal WorkItem skip checks.
2. Atomic single-transaction ``WorkItemGroup`` evaluation & exactly-once barrier sealing
   (executed BEFORE ``tracker.finalize`` so barrier state & cascade cancellations enter diffs,
   ``diff_hash``, ``ontology_ledger``, and ``SyncRule``).
3. Propagated ``dispatch_depth`` across concurrent worker threads so ``DISPATCH_DEPTH_EXCEEDED``
   enforces recursion caps identically in both ``inline`` and ``concurrent`` modes, plus
   thread-safe per-dispatch error reporting (zero shared-list race).
4. Deterministic clock-driven ``sweep_expired_barriers`` with ledger audit logging.
"""

from __future__ import annotations

import concurrent.futures
import json
import threading
import uuid
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Mapping

from sqlalchemy import Column, DateTime, Integer, MetaData, String, Table, Text, and_, select
from sqlalchemy.orm import Session

from ..dsl import Actor, EntityDiff, WorkItem, WorkItemGroup
from ..errors import GovernanceViolationError, InvariantError, PermissionDeniedError
from .outbox_dispatch import push_work_item_with_status
from .security import json_safe as _json_safe, sanitize_error_message

if TYPE_CHECKING:
    from .engine import OntologyRuntime

_TERMINAL_WI_STATUSES = frozenset({"COMPLETED", "REJECTED", "CANCELLED"})
_TERMINAL_GROUP_STATUSES = frozenset({"SATISFIED", "FAILED", "TIMED_OUT", "CANCELLED"})
_VALID_BARRIER_POLICIES = frozenset({"ALL", "QUORUM", "FIRST_SUCCESS"})


def build_work_dispatch_table(meta: MetaData) -> Table:
    """Define the built-in ``ontology_work_dispatch`` PSM durable queue table."""
    return Table(
        "ontology_work_dispatch",
        meta,
        Column("dispatch_id", String, primary_key=True),
        Column("kind", String, nullable=False, index=True),  # "work_item" | "barrier_sealed"
        Column("item_id", String, nullable=False, index=True),
        Column("target_name", String, nullable=False, index=True),
        Column("status", String, nullable=False, default="PENDING", index=True),
        Column("payload_json", Text, nullable=False, default="{}"),
        Column("attempts", Integer, nullable=False, default=0),
        Column("max_attempts", Integer, nullable=False, default=3),
        Column("lease_until", DateTime(timezone=True), nullable=True),
        Column("worker_id", String, nullable=False, default=""),
        Column("run_id", String, nullable=False, default=""),
        Column("last_error", Text, nullable=False, default=""),
        Column("created_at", DateTime(timezone=True), nullable=False),
        Column("updated_at", DateTime(timezone=True), nullable=False),
    )


class ConcurrentDispatchPool:
    """Bounded thread pool for true parallel post-commit WorkItem & barrier fan-out."""

    def __init__(self, max_workers: int = 8) -> None:
        self._max_workers = max(1, int(max_workers))
        self._executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=self._max_workers,
            thread_name_prefix="oo-work-dispatch",
        )
        self._lock = threading.Lock()
        self._futures: set[concurrent.futures.Future[Any]] = set()
        self._closed = False

    def submit(self, fn: Any, *args: Any, **kwargs: Any) -> concurrent.futures.Future[Any] | None:
        with self._lock:
            if self._closed:
                return None
            fut = self._executor.submit(fn, *args, **kwargs)
            self._futures.add(fut)

            def _cleanup(done_fut: concurrent.futures.Future[Any]) -> None:
                with self._lock:
                    self._futures.discard(done_fut)

            fut.add_done_callback(_cleanup)
            return fut

    def wait_all(self, timeout: float = 30.0) -> bool:
        """Wait until all currently submitted and transitively spawned dispatch futures finish."""
        deadline = datetime.now(timezone.utc) + timedelta(seconds=max(0.01, float(timeout)))
        while True:
            with self._lock:
                pending = list(self._futures)
            if not pending:
                return True
            remaining = (deadline - datetime.now(timezone.utc)).total_seconds()
            if remaining <= 0:
                return False
            _, not_done = concurrent.futures.wait(pending, timeout=remaining)
            if not_done:
                return False

    def shutdown(self) -> None:
        with self._lock:
            self._closed = True
        self._executor.shutdown(wait=True, cancel_futures=False)


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _serialize_member_summary(wi: WorkItem) -> dict[str, Any]:
    return {
        "item_id": str(wi.item_id),
        "to_target": str(wi.to_target or ""),
        "assignee_actor_id": str(wi.assignee_actor_id or ""),
        "claimed_by": str(wi.claimed_by or ""),
        "operation": str(wi.operation or ""),
        "summary": str(wi.summary or ""),
        "status": str(wi.status or ""),
        "resolution": str(wi.resolution or ""),
        "result_payload": _json_safe(dict(wi.result_payload or {})),
        "rls_scope": _json_safe(dict(wi.rls_scope or {})),
    }


def _build_barrier_event(
    group: WorkItemGroup,
    siblings: list[WorkItem],
    *,
    run_id: str | None = None,
    dispatch_depth: int = 0,
) -> dict[str, Any]:
    return {
        "group_id": str(group.group_id),
        "reply_role": str(group.reply_role or ""),
        "operation": str(group.operation or ""),
        "policy": str(group.policy or "ALL"),
        "quorum_count": int(group.quorum_count or 0),
        "status": str(group.status),
        "total_items": int(group.total_items or 0),
        "completed_count": int(group.completed_count or 0),
        "rejected_count": int(group.rejected_count or 0),
        "cancelled_count": int(group.cancelled_count or 0),
        "rls_scope": _json_safe(dict(group.rls_scope or {})),
        "sealed_at": group.sealed_at.isoformat() if group.sealed_at is not None else "",
        "seal_reason": str(group.seal_reason or ""),
        "run_id": str(run_id or ""),
        "_dispatch_depth": int(dispatch_depth),
        "members": [_serialize_member_summary(w) for w in sorted(siblings, key=lambda x: str(x.item_id))],
    }


def _validate_group_configuration(group: WorkItemGroup) -> None:
    policy = str(group.policy or "ALL").strip().upper()
    if policy not in _VALID_BARRIER_POLICIES:
        raise InvariantError(
            f"WorkItemGroup:{group.group_id} 不支持的汇合策略 {group.policy!r}（仅支持 ALL / QUORUM / FIRST_SUCCESS）",
            code="INVALID_WORK_ITEM_GROUP_POLICY",
        )
    if policy == "QUORUM":
        q = int(group.quorum_count or 0)
        if q < 1:
            raise InvariantError(
                f"WorkItemGroup:{group.group_id} 的 QUORUM 策略要求 quorum_count >= 1，收到 {q}",
                code="INVALID_WORK_ITEM_GROUP_POLICY",
            )


def _evaluate_policy(
    group: WorkItemGroup,
    *,
    total: int,
    completed: int,
    rejected: int,
    cancelled: int,
) -> tuple[str | None, str]:
    """Return ``(new_status, reason)`` if barrier should seal now, else ``(None, '')``."""
    policy = str(group.policy or "ALL").strip().upper()
    open_remaining = max(0, total - completed - rejected - cancelled)

    if policy == "FIRST_SUCCESS":
        if completed >= 1:
            return "SATISFIED", f"首份成功回执已达成（已完成 {completed}/{total}）"
        if open_remaining == 0 and total > 0:
            return "FAILED", f"全部 {total} 项待办均未成功（退回 {rejected}，取消 {cancelled}）"
        return None, ""

    if policy == "QUORUM":
        quorum = max(1, int(group.quorum_count or 1))
        if completed >= quorum:
            return "SATISFIED", f"已达成法定人数 {completed}/{quorum}（总计 {total}）"
        if completed + open_remaining < quorum and (bool(group.fail_fast) or open_remaining == 0):
            return (
                "FAILED",
                f"法定人数 {quorum} 已不可达（已完成 {completed}，退回 {rejected}，取消 {cancelled}，剩余 {open_remaining}）",
            )
        return None, ""

    require_all = bool(group.require_all_completed)
    if require_all:
        if bool(group.fail_fast) and (rejected + cancelled) > 0:
            return "FAILED", f"快速失败封口：出现未通过项（退回 {rejected}，取消 {cancelled}）"
        if open_remaining == 0 and total > 0:
            if rejected == 0 and cancelled == 0 and completed == total:
                return "SATISFIED", f"全部 {total} 项待办均已完成"
            return "FAILED", f"未全部完成（完成 {completed}，退回 {rejected}，取消 {cancelled}，总计 {total}）"
        return None, ""

    if open_remaining == 0 and total > 0:
        return "SATISFIED", f"全部 {total} 项待办均已收口（完成 {completed}，退回 {rejected}，取消 {cancelled}）"
    return None, ""


def _insert_dispatch_row_idempotent(
    rt: "OntologyRuntime",
    conn: Any,
    *,
    dispatch_id: str,
    kind: str,
    item_id: str,
    target_name: str,
    payload: Mapping[str, Any],
    run_id: str | None = None,
) -> None:
    now = rt.clock.now
    exists = conn.execute(
        select(rt._work_dispatch_tbl.c.dispatch_id).where(rt._work_dispatch_tbl.c.dispatch_id == dispatch_id)
    ).first()
    if exists is not None:
        return
    conn.execute(
        rt._work_dispatch_tbl.insert().values(
            dispatch_id=dispatch_id,
            kind=kind,
            item_id=item_id,
            target_name=target_name,
            status="PENDING",
            payload_json=json.dumps(_json_safe(dict(payload)), ensure_ascii=False, sort_keys=True),
            attempts=0,
            max_attempts=3,
            lease_until=None,
            worker_id="",
            run_id=str(run_id or ""),
            last_error="",
            created_at=now,
            updated_at=now,
        )
    )


def _clean_rls_scope(raw: Mapping[str, Any] | None) -> dict[str, str]:
    if not isinstance(raw, Mapping):
        return {}
    return {str(k): str(v) for k, v in raw.items() if v is not None and str(v) != ""}


def evaluate_work_item_barriers_in_tx(
    rt: "OntologyRuntime",
    session: Session,
    *,
    created_entities: Mapping[tuple[str, str], Any],
    updated_entities: Mapping[tuple[str, str], tuple[Any, Mapping[str, Any]]],
    actor: Actor | None = None,
    run_id: str | None = None,
    dispatch_depth: int = 0,
) -> tuple[set[str], list[tuple[str, dict[str, Any]]]]:
    """Atomically validate, update & seal affected ``WorkItemGroup`` barriers inside the active TX.

    MUST be invoked BEFORE ``tracker.finalize(session)`` (while ``before_flush`` is attached)
    so barrier status changes and cascade-cancelled sibling WorkItems enter ``ActionResult.diff``,
    ``diff_hash``, ``ontology_ledger``, and ``SyncRule``.

    Returns ``(suppressed_group_ids, sealed_barrier_dispatches)``.
    """
    session.flush()

    affected_group_ids: set[str] = set()
    attached_items_by_group: dict[str, list[WorkItem]] = {}
    updated_member_items_by_group: dict[str, list[WorkItem]] = {}
    cancelled_in_this_tx: set[str] = set()

    for obj in created_entities.values():
        if isinstance(obj, WorkItemGroup):
            _validate_group_configuration(obj)
            affected_group_ids.add(str(obj.group_id))
        elif isinstance(obj, WorkItem):
            gid = str(getattr(obj, "group_id", "") or "").strip()
            if gid:
                affected_group_ids.add(gid)
                attached_items_by_group.setdefault(gid, []).append(obj)

    for upd_obj, before_map in updated_entities.values():
        if isinstance(upd_obj, WorkItemGroup):
            gid = str(upd_obj.group_id)
            affected_group_ids.add(gid)
            if before_map.get("status") == "OPEN" and str(upd_obj.status) == "CANCELLED":
                cancelled_in_this_tx.add(gid)
        elif isinstance(upd_obj, WorkItem):
            cur_gid = str(getattr(upd_obj, "group_id", "") or "").strip()
            if cur_gid:
                affected_group_ids.add(cur_gid)
                if "group_id" in before_map and str(before_map.get("group_id") or "").strip() != cur_gid:
                    attached_items_by_group.setdefault(cur_gid, []).append(upd_obj)
                else:
                    updated_member_items_by_group.setdefault(cur_gid, []).append(upd_obj)

    if not affected_group_ids:
        return set(), []

    suppressed_group_ids: set[str] = set()
    sealed_barriers: list[tuple[str, dict[str, Any]]] = []
    dialect_name = rt.engine.dialect.name

    for gid in sorted(affected_group_ids):
        stmt = select(WorkItemGroup).where(WorkItemGroup.group_id == gid)
        if dialect_name != "sqlite":
            stmt = stmt.with_for_update()
        group = session.scalars(stmt).first()
        if group is None:
            continue

        g_scope = _clean_rls_scope(getattr(group, "rls_scope", None))

        # META-P0-1: Enforce strict tenant/group RLS ownership BEFORE terminal-status checks
        # (prevents cross-tenant barrier hijacking, reparenting, cascade-cancel DoS, and status side channels).
        if gid in attached_items_by_group:
            if actor is not None and not rt._is_rls_unscoped(actor):
                if (not g_scope and bool(actor.rls_tags)) or not rt._work_item_rls_allows(actor, g_scope):
                    raise PermissionDeniedError(
                        f"当前岗位无权向数据范围之外的协同汇合组 {gid!r} 挂载待办",
                        code="RLS_WRITE_FORBIDDEN",
                    )
            for wi in attached_items_by_group[gid]:
                w_scope = _clean_rls_scope(getattr(wi, "rls_scope", None))
                for gk, gv in g_scope.items():
                    if w_scope.get(gk) != gv:
                        raise PermissionDeniedError(
                            f"待办 {wi.item_id!r} 的数据范围与协同汇合组 {gid!r} 不匹配，禁止跨租户挂载",
                            code="RLS_WRITE_FORBIDDEN",
                        )

        for wi in updated_member_items_by_group.get(gid, ()):
            w_scope = _clean_rls_scope(getattr(wi, "rls_scope", None))
            for gk, gv in g_scope.items():
                if gk in w_scope and w_scope[gk] != gv:
                    raise PermissionDeniedError(
                        f"待办 {wi.item_id!r} 的数据范围与协同汇合组 {gid!r} 冲突",
                        code="RLS_WRITE_FORBIDDEN",
                    )

        if bool(group.suppress_member_replies):
            suppressed_group_ids.add(gid)

        # Reject adding or reparenting sibling WorkItems into an already-sealed group
        if gid in attached_items_by_group and str(group.status) in _TERMINAL_GROUP_STATUSES:
            raise InvariantError(
                f"协同汇合组 {gid!r} 已处于终态 {group.status!r}，禁止继续追加待办",
                code="WORK_ITEM_GROUP_CLOSED",
            )

        siblings = list(session.scalars(select(WorkItem).where(WorkItem.group_id == gid)).all())

        # Handle explicit WorkItemGroup.cancel() executed in this transaction
        if gid in cancelled_in_this_tx:
            if group.sealed_at is None:
                group.sealed_at = rt.clock.now
            if bool(group.cancel_remaining_on_seal):
                for sib in siblings:
                    if str(sib.status) in ("OPEN", "IN_PROGRESS"):
                        sib.status = "CANCELLED"
                        sib.resolution = f"协同组 {gid} 已取消，自动取消剩余待办"
            group.total_items = max(int(group.total_items or 0), len(siblings))
            group.completed_count = sum(1 for w in siblings if str(w.status) == "COMPLETED")
            group.rejected_count = sum(1 for w in siblings if str(w.status) == "REJECTED")
            group.cancelled_count = sum(1 for w in siblings if str(w.status) == "CANCELLED")
            continue

        # Never mutate sealed snapshot counts on late replies after barrier already sealed!
        if str(group.status) in _TERMINAL_GROUP_STATUSES:
            continue

        total = max(int(group.total_items or 0), len(siblings))
        completed = sum(1 for w in siblings if str(w.status) == "COMPLETED")
        rejected = sum(1 for w in siblings if str(w.status) == "REJECTED")
        cancelled = sum(1 for w in siblings if str(w.status) == "CANCELLED")

        group.total_items = total
        group.completed_count = completed
        group.rejected_count = rejected
        group.cancelled_count = cancelled

        if str(group.status) == "OPEN" and total > 0:
            new_status, reason = _evaluate_policy(
                group,
                total=total,
                completed=completed,
                rejected=rejected,
                cancelled=cancelled,
            )
            if new_status is not None:
                group.status = new_status
                group.sealed_at = rt.clock.now
                group.seal_reason = reason

                if bool(group.cancel_remaining_on_seal):
                    for sib in siblings:
                        if str(sib.status) in ("OPEN", "IN_PROGRESS"):
                            sib.status = "CANCELLED"
                            sib.resolution = f"协同组 {gid} 已封口（{new_status}），自动取消剩余待办"
                    group.cancelled_count = sum(1 for w in siblings if str(w.status) == "CANCELLED")

                event_dict = _build_barrier_event(
                    group,
                    siblings,
                    run_id=run_id,
                    dispatch_depth=dispatch_depth,
                )
                dispatch_id = f"barrier:{gid}"
                sealed_barriers.append((dispatch_id, event_dict))

    session.flush()
    return suppressed_group_ids, sealed_barriers


def enqueue_barriers_in_tx(
    rt: "OntologyRuntime",
    conn: Any,
    sealed_barriers: list[tuple[str, dict[str, Any]]],
    *,
    run_id: str | None = None,
) -> list[str]:
    """Persistently enqueue sealed barrier notifications into ``ontology_work_dispatch``."""
    dispatch_ids: list[str] = []
    for did, event_dict in sealed_barriers:
        _insert_dispatch_row_idempotent(
            rt,
            conn,
            dispatch_id=did,
            kind="barrier_sealed",
            item_id=str(event_dict.get("group_id") or ""),
            target_name=str(event_dict.get("reply_role") or ""),
            payload=event_dict,
            run_id=run_id,
        )
        dispatch_ids.append(did)
    return dispatch_ids


def enqueue_open_work_items_in_tx(
    rt: "OntologyRuntime",
    conn: Any,
    created_open_items: list[dict[str, Any]],
    *,
    run_id: str | None = None,
    dispatch_depth: int = 0,
) -> list[str]:
    """Persistently enqueue newly created OPEN WorkItems into ``ontology_work_dispatch``."""
    dispatch_ids: list[str] = []
    for item_dict in created_open_items:
        item_id = str(item_dict.get("item_id") or "").strip()
        if not item_id or str(item_dict.get("status") or "") != "OPEN":
            continue
        did = f"work_item:{item_id}"
        enriched = dict(item_dict)
        enriched["_dispatch_depth"] = int(dispatch_depth)
        _insert_dispatch_row_idempotent(
            rt,
            conn,
            dispatch_id=did,
            kind="work_item",
            item_id=item_id,
            target_name=str(item_dict.get("to_target") or ""),
            payload=enriched,
            run_id=run_id,
        )
        dispatch_ids.append(did)
    return dispatch_ids


def push_barrier_sealed(
    rt: "OntologyRuntime",
    barrier_event: dict[str, Any],
    *,
    dispatch_depth_var: ContextVar[int],
    run_id: str | None = None,
) -> tuple[bool, str, Any]:
    """Deliver a sealed ``WorkItemGroup`` barrier notification to its ``reply_role`` handler.

    Returns ``(delivered, error_message, result)``.
    """
    reply_role = str(barrier_event.get("reply_role") or "").strip()
    ts = rt.clock.now.isoformat()
    rec: dict[str, Any] = {
        "group_id": str(barrier_event.get("group_id") or ""),
        "run_id": str(run_id or barrier_event.get("run_id") or ""),
        "reply_role": reply_role,
        "status": str(barrier_event.get("status") or ""),
        "completed_count": int(barrier_event.get("completed_count") or 0),
        "rejected_count": int(barrier_event.get("rejected_count") or 0),
        "cancelled_count": int(barrier_event.get("cancelled_count") or 0),
        "timestamp": ts,
        "delivered_to_runner": False,
    }
    if not reply_role or reply_role not in rt.ontology.roles:
        rt.barrier_log.append(rec)
        return True, "", None
    handler = rt._bindings.get(reply_role)
    if handler is None:
        rt.barrier_log.append(rec)
        return True, "", None
    if dispatch_depth_var.get() >= rt._max_dispatch_depth:
        rec["error_message"] = "DISPATCH_DEPTH_EXCEEDED"
        rt.barrier_log.append(rec)
        return False, "DISPATCH_DEPTH_EXCEEDED", None
    d_tok = dispatch_depth_var.set(dispatch_depth_var.get() + 1)
    try:
        clean_event = {k: v for k, v in barrier_event.items() if k != "_dispatch_depth"}
        if hasattr(handler, "handle_barrier_sealed"):
            out = handler.handle_barrier_sealed(rt, clean_event)
            rec["delivered_to_runner"] = True
            rt.barrier_log.append(rec)
            return True, "", out
        if hasattr(handler, "handle_work_item_reply"):
            synth = {
                "item_id": f"BARRIER:{clean_event.get('group_id', '')}",
                "group_id": str(clean_event.get("group_id") or ""),
                "reply_role": reply_role,
                "from_role": reply_role,
                "to_target": reply_role,
                "status": str(clean_event.get("status") or ""),
                "resolution": str(clean_event.get("seal_reason") or ""),
                "result_payload": clean_event,
                "rls_scope": dict(clean_event.get("rls_scope") or {}),
            }
            out = handler.handle_work_item_reply(rt, synth)
            rec["delivered_to_runner"] = True
            rt.barrier_log.append(rec)
            return True, "", out
        rt.barrier_log.append(rec)
        return True, "", None
    except Exception as exc:
        err_msg = sanitize_error_message(str(exc))
        rec["error_message"] = err_msg
        rt.barrier_log.append(rec)
        return False, err_msg, None
    finally:
        dispatch_depth_var.reset(d_tok)


def _claim_and_execute_dispatch_row(
    rt: "OntologyRuntime",
    dispatch_id: str,
    *,
    dispatch_depth_var: ContextVar[int],
    worker_id: str = "local",
    lease_seconds: int = 300,
    is_replay: bool = False,
) -> dict[str, Any] | None:
    """Atomically claim one ``ontology_work_dispatch`` row, invoke its handler, and mark terminal state."""
    now = rt.clock.now
    now_utc = _as_utc(now)
    tbl = rt._work_dispatch_tbl
    dialect_name = rt.engine.dialect.name

    def _claim(conn: Any) -> dict[str, Any] | None:
        stmt = select(tbl).where(tbl.c.dispatch_id == dispatch_id)
        if dialect_name != "sqlite":
            stmt = stmt.with_for_update(skip_locked=True)
        row = conn.execute(stmt).mappings().first()
        if row is None:
            return None
        status = str(row["status"])
        if status in ("DELIVERED", "DEAD_LETTER"):
            return None
        lease_until = _as_utc(row.get("lease_until"))
        lease_expired = bool(status == "CLAIMED" and lease_until is not None and now_utc is not None and lease_until <= now_utc)
        if status == "CLAIMED" and not lease_expired:
            return None

        target_name = str(row["target_name"] or "")
        # Leave PENDING when no runtime handler is bound yet so later restart/bind can pick it up!
        if not target_name or rt._bindings.get(target_name) is None:
            return None

        old_attempts = int(row.get("attempts") or 0)
        next_attempts = old_attempts + 1
        if lease_expired:
            where_clause = and_(
                tbl.c.dispatch_id == dispatch_id,
                tbl.c.status == "CLAIMED",
                tbl.c.attempts == old_attempts,
                tbl.c.lease_until <= now,
            )
        else:
            where_clause = and_(
                tbl.c.dispatch_id == dispatch_id,
                tbl.c.status.in_(("PENDING", "FAILED")),
                tbl.c.attempts == old_attempts,
            )

        upd = conn.execute(
            tbl.update()
            .where(where_clause)
            .values(
                status="CLAIMED",
                attempts=next_attempts,
                lease_until=now + timedelta(seconds=lease_seconds),
                worker_id=worker_id,
                updated_at=now,
            )
        )
        if (upd.rowcount or 0) != 1:
            return None
        return {
            "dispatch_id": str(row["dispatch_id"]),
            "kind": str(row["kind"]),
            "item_id": str(row["item_id"]),
            "target_name": target_name,
            "payload": json.loads(str(row["payload_json"] or "{}")),
            "attempts": next_attempts,
            "max_attempts": int(row.get("max_attempts") or 3),
            "run_id": str(row.get("run_id") or ""),
        }

    claimed = rt._run_write_tx(_claim)
    if claimed is None:
        return None

    kind = claimed["kind"]
    payload = dict(claimed["payload"])
    persisted_depth = 0 if is_replay else int(payload.pop("_dispatch_depth", 0) or 0)
    eff_depth = max(dispatch_depth_var.get(), persisted_depth)
    depth_tok = dispatch_depth_var.set(eff_depth)

    def _finish_row(final_st: str, err_text: str) -> None:
        def _upd(conn: Any) -> None:
            conn.execute(
                tbl.update()
                .where(
                    and_(
                        tbl.c.dispatch_id == dispatch_id,
                        tbl.c.status == "CLAIMED",
                        tbl.c.attempts == claimed["attempts"],
                    )
                )
                .values(
                    status=final_st,
                    lease_until=None,
                    last_error=err_text,
                    updated_at=rt.clock.now,
                )
            )

        rt._run_write_tx(_upd)

    err_msg = ""
    delivered = False
    force_dead_letter = False
    try:
        if kind == "work_item":
            # Skip already-terminal WorkItems (prevents duplicate delivery on stale/post-completion crashes)
            with rt._session_factory() as check_sess:
                live_wi = check_sess.get(WorkItem, str(claimed["item_id"]))
                if live_wi is not None and str(live_wi.status) in _TERMINAL_WI_STATUSES:
                    _finish_row("DELIVERED", "")
                    return {
                        "dispatch_id": dispatch_id,
                        "kind": kind,
                        "item_id": claimed["item_id"],
                        "target_name": claimed["target_name"],
                        "status": "DELIVERED",
                        "skipped_terminal": True,
                        "error": "",
                    }
            delivered, err_msg, _out = push_work_item_with_status(
                rt,
                payload,
                dispatch_depth_var=dispatch_depth_var,
                run_id=claimed["run_id"] or None,
            )
        elif kind == "barrier_sealed":
            delivered, err_msg, _out = push_barrier_sealed(
                rt,
                payload,
                dispatch_depth_var=dispatch_depth_var,
                run_id=claimed["run_id"] or None,
            )
    except GovernanceViolationError as gexc:
        if getattr(gexc, "code", "") == "DISPATCH_DEPTH_EXCEEDED":
            _finish_row("DEAD_LETTER", "DISPATCH_DEPTH_EXCEEDED")
            if rt._dispatch_pool is None:
                raise
            return {
                "dispatch_id": dispatch_id,
                "kind": kind,
                "item_id": claimed["item_id"],
                "target_name": claimed["target_name"],
                "status": "DEAD_LETTER",
                "error": "DISPATCH_DEPTH_EXCEEDED",
            }
        err_msg = sanitize_error_message(str(gexc))
        delivered = False
        force_dead_letter = True
    except Exception as exc:
        err_msg = sanitize_error_message(str(exc))
        delivered = False
    finally:
        dispatch_depth_var.reset(depth_tok)

    if delivered:
        final_status = "DELIVERED"
    elif force_dead_letter or claimed["attempts"] >= claimed["max_attempts"]:
        final_status = "DEAD_LETTER"
    else:
        final_status = "FAILED"

    _finish_row(final_status, err_msg)
    return {
        "dispatch_id": dispatch_id,
        "kind": kind,
        "item_id": claimed["item_id"],
        "target_name": claimed["target_name"],
        "status": final_status,
        "error": err_msg,
    }


def dispatch_post_commit_work_queue(
    rt: "OntologyRuntime",
    dispatch_ids: list[str],
    *,
    dispatch_depth_var: ContextVar[int],
) -> list[dict[str, Any]]:
    """Dispatch freshly enqueued post-commit WorkItems / sealed barriers (inline or concurrent)."""
    if not dispatch_ids:
        return []
    if rt._dispatch_pool is not None:
        for did in dispatch_ids:
            rt._dispatch_pool.submit(
                _claim_and_execute_dispatch_row,
                rt,
                did,
                dispatch_depth_var=dispatch_depth_var,
                worker_id=f"pool-{uuid.uuid4().hex[:6]}",
                is_replay=False,
            )
        return []
    results: list[dict[str, Any]] = []
    for did in dispatch_ids:
        res = _claim_and_execute_dispatch_row(
            rt, did, dispatch_depth_var=dispatch_depth_var, is_replay=False
        )
        if res is not None:
            results.append(res)
    return results


def dispatch_pending_work_queue(
    rt: "OntologyRuntime",
    *,
    dispatch_depth_var: ContextVar[int],
    target: type | str | None = None,
) -> list[dict[str, Any]]:
    """Replay all durable PENDING / retryable FAILED / lease-expired dispatches after restart or bind."""
    target_name = target.__name__ if isinstance(target, type) else (str(target) if target else None)
    now_utc = _as_utc(rt.clock.now)
    tbl = rt._work_dispatch_tbl

    with rt.engine.connect() as conn:
        stmt = select(tbl).where(tbl.c.status.in_(("PENDING", "FAILED", "CLAIMED"))).order_by(tbl.c.created_at.asc())
        if target_name:
            stmt = stmt.where(tbl.c.target_name == target_name)
        rows = conn.execute(stmt).mappings().all()

    candidate_ids: list[str] = []
    for row in rows:
        st = str(row["status"])
        if st == "CLAIMED":
            lu = _as_utc(row.get("lease_until"))
            if lu is not None and now_utc is not None and lu > now_utc:
                continue
        tgt = str(row["target_name"] or "")
        if tgt and rt._bindings.get(tgt) is not None:
            candidate_ids.append(str(row["dispatch_id"]))

    if not candidate_ids:
        return []

    if rt._dispatch_pool is not None:
        futs = [
            rt._dispatch_pool.submit(
                _claim_and_execute_dispatch_row,
                rt,
                did,
                dispatch_depth_var=dispatch_depth_var,
                worker_id=f"replay-{uuid.uuid4().hex[:6]}",
                is_replay=True,
            )
            for did in candidate_ids
        ]
        out: list[dict[str, Any]] = []
        for f in futs:
            if f is not None:
                r = f.result()
                if r is not None:
                    out.append(r)
        return out

    out = []
    for did in candidate_ids:
        r = _claim_and_execute_dispatch_row(
            rt, did, dispatch_depth_var=dispatch_depth_var, is_replay=True
        )
        if r is not None:
            out.append(r)
    return out


def work_dispatch_records(
    rt: "OntologyRuntime",
    *,
    status: str | None = None,
    kind: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Inspect persisted ``ontology_work_dispatch`` queue rows (PSM diagnostic API)."""
    tbl = rt._work_dispatch_tbl
    stmt = select(tbl).order_by(tbl.c.created_at.asc()).limit(max(1, int(limit)))
    if status:
        stmt = stmt.where(tbl.c.status == str(status))
    if kind:
        stmt = stmt.where(tbl.c.kind == str(kind))
    with rt.engine.connect() as conn:
        rows = conn.execute(stmt).mappings().all()
    out: list[dict[str, Any]] = []
    for r in rows:
        out.append(
            {
                "dispatch_id": str(r["dispatch_id"]),
                "kind": str(r["kind"]),
                "item_id": str(r["item_id"]),
                "target_name": str(r["target_name"]),
                "status": str(r["status"]),
                "attempts": int(r["attempts"] or 0),
                "max_attempts": int(r["max_attempts"] or 3),
                "worker_id": str(r["worker_id"] or ""),
                "last_error": str(r["last_error"] or ""),
                "created_at": r["created_at"].isoformat() if hasattr(r["created_at"], "isoformat") else str(r["created_at"] or ""),
            }
        )
    return out


def sweep_expired_barriers(
    rt: "OntologyRuntime",
    *,
    dispatch_depth_var: ContextVar[int],
) -> list[dict[str, Any]]:
    """Atomically seal OPEN ``WorkItemGroup`` barriers whose ``deadline_at <= clock.now`` to ``TIMED_OUT``."""
    now = rt.clock.now
    now_utc = _as_utc(now)
    sealed_dispatch_ids: list[str] = []
    sealed_events: list[dict[str, Any]] = []
    dialect_name = rt.engine.dialect.name
    sweeper_actor = Actor(actor_id="system:barrier_sweeper", role="system")

    def _sweep_conn(conn: Any) -> None:
        sealed_dispatch_ids.clear()
        sealed_events.clear()
        session = Session(bind=conn, expire_on_commit=False, future=True)
        try:
            stmt = select(WorkItemGroup).where(
                WorkItemGroup.status == "OPEN",
                WorkItemGroup.deadline_at.is_not(None),
            )
            if dialect_name != "sqlite":
                stmt = stmt.with_for_update(skip_locked=True)
            candidates = list(session.scalars(stmt).all())
            for group in candidates:
                dl = _as_utc(group.deadline_at)
                if dl is None or now_utc is None or dl > now_utc:
                    continue
                gid = str(group.group_id)
                before_grp = group.to_dict(mask=False)
                siblings = list(session.scalars(select(WorkItem).where(WorkItem.group_id == gid)).all())
                group.status = "TIMED_OUT"
                group.sealed_at = now
                group.seal_reason = f"协同组 {gid} 已到达截止时间（{dl.isoformat()}），超时封口"
                tx_diffs: list[EntityDiff] = []
                if bool(group.cancel_remaining_on_seal):
                    for sib in siblings:
                        if str(sib.status) in ("OPEN", "IN_PROGRESS"):
                            before_sib = sib.to_dict(mask=False)
                            sib.status = "CANCELLED"
                            sib.resolution = f"协同组 {gid} 超时封口，自动取消未处理待办"
                            tx_diffs.append(
                                EntityDiff(
                                    entity_type=type(sib).__name__,
                                    entity_id=str(sib.item_id),
                                    op="UPDATE",
                                    before={"status": before_sib.get("status")},
                                    after={"status": "CANCELLED", "resolution": sib.resolution},
                                )
                            )
                group.total_items = max(int(group.total_items or 0), len(siblings))
                group.completed_count = sum(1 for w in siblings if str(w.status) == "COMPLETED")
                group.rejected_count = sum(1 for w in siblings if str(w.status) == "REJECTED")
                group.cancelled_count = sum(1 for w in siblings if str(w.status) == "CANCELLED")
                session.flush()
                tx_diffs.insert(
                    0,
                    EntityDiff(
                        entity_type="WorkItemGroup",
                        entity_id=gid,
                        op="UPDATE",
                        before={"status": before_grp.get("status")},
                        after={"status": "TIMED_OUT", "sealed_at": now.isoformat(), "seal_reason": group.seal_reason},
                    ),
                )
                rt._append_ledger(
                    run_id=f"sweep_{uuid.uuid4().hex[:12]}",
                    actor=sweeper_actor,
                    action_name="system:barrier_timeout",
                    params={"group_id": gid, "deadline_at": dl.isoformat()},
                    diffs=tuple(tx_diffs),
                    status="COMMITTED",
                    conn=conn,
                )
                ev = _build_barrier_event(group, siblings)
                did = f"barrier:{gid}"
                _insert_dispatch_row_idempotent(
                    rt,
                    conn,
                    dispatch_id=did,
                    kind="barrier_sealed",
                    item_id=gid,
                    target_name=str(group.reply_role or ""),
                    payload=ev,
                )
                sealed_dispatch_ids.append(did)
                sealed_events.append(ev)
        finally:
            session.close()

    rt._run_write_tx(_sweep_conn)

    if rt.auto_dispatch and sealed_dispatch_ids:
        dispatch_post_commit_work_queue(rt, sealed_dispatch_ids, dispatch_depth_var=dispatch_depth_var)

    return sealed_events
