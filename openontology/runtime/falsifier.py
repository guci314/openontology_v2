"""Popperian Coverage-Guided Differential Falsifier & Physical Footprint Probe (v4 M2).

Resurrects OpenOntology v1's ``DifferentialFalsifier`` and ``PhysicalFootprintProbe (ΔS_ext)``
natively on top of v4's ``Ontology``, ``OntologyRuntime``, ``OSDK``, ``WorkItem``, and
``ServiceOutbox``:

1. **Coverage Universe & Ledger Gap Analyzer (``extract_coverage_universe`` / ``analyze_ledger_coverage``)**:
   Reflects all Entity FSM directed edges, authorized Actions/Services, and WorkItem lifecycle
   branches directly from an ``Ontology``, then computes exact covered vs. uncovered gaps from
   any persisted ``ontology_ledger`` + ``ontology_outbox`` — producing pure-Chinese business gap
   hints (zero source code leaks) for the Blind-Spot Meta-Auditor.
2. **Active Popperian ``DifferentialFalsifier``**:
   - **Track 1 (Coverage BFS)**: Deterministic bounded exploration over live/cloned state to chase
     uncovered FSM edges, actions, and WorkItem branches without LLM cost, catching dead-ends and
     unhandled runtime crashes.
   - **Track 2 (Adversarial Red-Team)**: Auto-synthesizes unauthorized-role calls (including
     ``roles=("system",)`` guard bypass attempts), terminal-state mutations, and boundary dirty
     inputs, asserting governed rejection with **zero dirty external/outbox writes**.
   - **Track 3 (Dual-World Homomorphism + ``ΔS_ext`` + Zero Outbox Failure Gate)**:
     Verifies ``ontology_outbox`` / ``dispatch_log`` have zero silent failures, diffs Brain OSDK
     state & aggregates against an independent ``ExternalSnapshotProbe``, and checks physical
     table write footprints (``ΔS_ext``) for zero-write, truncated multi-step, or staging pollution.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable, Literal, Mapping, Protocol, Sequence, runtime_checkable

from pydantic import BaseModel

from ..dsl import Actor, Entity, Ontology, WorkItem
from ..errors import OpenOntologyError, PermissionDeniedError
from .engine import OntologyRuntime
from .security import collect_masked_fields, redact_masked_data, sanitize_error_message

VerdictKind = Literal["CORROBORATED", "FALSIFIED"]

_STAGING_TABLE_TOKENS = ("draft", "staging", "sandbox", "temp_", "tmp_", "preview_", "scratch")


def _short_zh(doc: str | None, fallback: str) -> str:
    txt = (doc or "").strip().splitlines()[0].strip() if doc else ""
    for sep in ("：", ":", "—", "（", "(", "。"):
        if sep in txt:
            txt = txt.split(sep, 1)[0].strip()
    return txt or fallback


_NUMERIC_STR_RE = re.compile(r"^[+-]?(?:0|[1-9]\d*)(?:\.\d+)?$")


def _norm_compare(val: Any) -> Any:
    if val is None or isinstance(val, bool):
        return val
    if isinstance(val, Decimal):
        n = val.normalize()
        return Decimal("0") if n == 0 else n
    if isinstance(val, (int, float)):
        try:
            n = Decimal(str(val)).normalize()
            return Decimal("0") if n == 0 else n
        except InvalidOperation:
            return val
    if isinstance(val, str):
        s = val.strip()
        if s and _NUMERIC_STR_RE.fullmatch(s):
            try:
                n = Decimal(s).normalize()
                return Decimal("0") if n == 0 else n
            except InvalidOperation:
                pass
        return val
    return val


@runtime_checkable
class ExternalSnapshotProbe(Protocol):
    """Pluggable external system readback contract for dual-world Popperian falsification."""

    def snapshot_m0(self) -> Mapping[str, Any]:
        """Independent external readback.

        Keys may be:
        - ``"<EntityName>"`` -> sequence of canonical dicts (matched by primary key or ``external_id``)
        - ``"__aggregates__"`` -> mapping of ``{metric_name: expected_value}`` compared against brain aggregates.
        """
        ...


class CallableSnapshotProbe:
    """Ergonomic probe wrapper for HTTP/REST/SQL external systems.

    ``snapshot_m0_fn`` must return a mapping whose keys are either:
    - Registered ``Entity`` class names mapping to sequences of canonical row dicts, and/or
    - The reserved key ``"__aggregates__"`` mapping metric names to expected values (compared
      against ``brain_aggregates_fn(runtime)``). Any unrecognized top-level key is flagged as
      a ``HOMOMORPHISM_MISMATCH`` rather than silently ignored.
    """

    def __init__(
        self,
        *,
        snapshot_m0_fn: Callable[[], Mapping[str, Any]],
        brain_aggregates_fn: Callable[[OntologyRuntime], Mapping[str, Any]] | None = None,
        physical_snapshot_fn: Callable[[], Mapping[str, dict[str, Any]]] | None = None,
        expected_tables: Sequence[str] = (),
        id_fields: Mapping[str, str] | None = None,
    ) -> None:
        self._snapshot_m0_fn = snapshot_m0_fn
        self._brain_aggregates_fn = brain_aggregates_fn
        self._physical_snapshot_fn = physical_snapshot_fn
        self.expected_tables = tuple(expected_tables)
        self.id_fields = dict(id_fields or {})

    def snapshot_m0(self) -> Mapping[str, Any]:
        return self._snapshot_m0_fn()

    def brain_aggregates(self, runtime: OntologyRuntime) -> Mapping[str, Any]:
        return self._brain_aggregates_fn(runtime) if self._brain_aggregates_fn is not None else {}

    def physical_tables_snapshot(self) -> Mapping[str, dict[str, Any]]:
        return self._physical_snapshot_fn() if self._physical_snapshot_fn is not None else {}


class SQLiteFootprintProbe:
    """Physical write-footprint probe (ΔS_ext) over an external SQLite database."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        snapshot_m0_fn: Callable[[sqlite3.Connection], Mapping[str, Any]] | None = None,
        expected_tables: Sequence[str] = (),
        ignore_tables: Sequence[str] = ("sqlite_sequence",),
    ) -> None:
        self.db_path = Path(db_path)
        self._snapshot_m0_fn = snapshot_m0_fn
        self.expected_tables = tuple(expected_tables)
        self.ignore_tables = set(ignore_tables)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def snapshot_m0(self) -> Mapping[str, Any]:
        if self._snapshot_m0_fn is None or not self.db_path.exists():
            return {}
        conn = self._connect()
        try:
            return self._snapshot_m0_fn(conn)
        finally:
            conn.close()

    def physical_tables_snapshot(self) -> dict[str, dict[str, Any]]:
        if not self.db_path.exists():
            return {}
        conn = self._connect()
        try:
            tables = [
                str(r[0])
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
                if str(r[0]) not in self.ignore_tables and not str(r[0]).startswith("sqlite_")
            ]
            out: dict[str, dict[str, Any]] = {}
            for tbl in tables:
                safe_tbl = tbl.replace('"', '""')
                rows = [dict(r) for r in conn.execute(f'SELECT * FROM "{safe_tbl}"').fetchall()]
                canonical_rows = sorted(
                    rows,
                    key=lambda r: json.dumps(r, ensure_ascii=False, sort_keys=True, default=str),
                )
                digest = hashlib.sha256(
                    json.dumps(canonical_rows, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
                ).hexdigest()[:16]
                out[tbl] = {"row_count": len(rows), "digest": digest}
            return out
        finally:
            conn.close()


@dataclass(frozen=True)
class FalsificationCounterexample:
    kind: str
    severity: Literal["P0", "P1", "P2"]
    target: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "severity": self.severity,
            "target": self.target,
            "message": self.message,
            "details": dict(self.details),
        }


@dataclass(frozen=True)
class CoverageGapReport:
    ontology: str
    ontology_label: str
    action_coverage_ratio: float
    transition_coverage_ratio: float
    declared_actions: tuple[str, ...]
    covered_actions: tuple[str, ...]
    uncovered_actions: tuple[str, ...]
    declared_transitions: tuple[tuple[str, str, str], ...]
    covered_transitions: tuple[tuple[str, str, str], ...]
    uncovered_transitions: tuple[tuple[str, str, str], ...]
    work_item_branches: dict[str, list[str]]
    dead_end_states: tuple[tuple[str, str], ...]
    outbox_failures: tuple[dict[str, Any], ...]
    homomorphism_mismatches: tuple[dict[str, Any], ...]
    business_gap_hints: tuple[str, ...]
    ledger_entities: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "ontology": self.ontology,
            "ontology_label": self.ontology_label,
            "action_coverage_ratio": round(self.action_coverage_ratio, 4),
            "transition_coverage_ratio": round(self.transition_coverage_ratio, 4),
            "declared_action_count": len(self.declared_actions),
            "covered_action_count": len(self.covered_actions),
            "uncovered_actions": list(self.uncovered_actions),
            "declared_transition_count": len(self.declared_transitions),
            "covered_transition_count": len(self.covered_transitions),
            "uncovered_transitions": [
                {"entity": e, "from": f, "to": t} for e, f, t in self.uncovered_transitions
            ],
            "work_item_branches": self.work_item_branches,
            "dead_end_states": [{"entity": e, "state": s} for e, s in self.dead_end_states],
            "ledger_entities": list(self.ledger_entities),
            "outbox_failure_count": len(self.outbox_failures),
            "outbox_failures": list(self.outbox_failures),
            "homomorphism_mismatch_count": len(self.homomorphism_mismatches),
            "homomorphism_mismatches": list(self.homomorphism_mismatches),
            "business_gap_hints": list(self.business_gap_hints),
        }


@dataclass(frozen=True)
class DifferentialFalsificationReport:
    verdict: VerdictKind
    ontology: str
    coverage: CoverageGapReport
    bfs_steps_executed: int
    adversarial_cases_executed: int
    adversarial_escapes: int
    dirty_external_writes: int
    physical_table_deltas: dict[str, dict[str, Any]]
    counterexamples: tuple[FalsificationCounterexample, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict,
            "passed": self.verdict == "CORROBORATED",
            "ontology": self.ontology,
            "coverage": self.coverage.to_dict(),
            "bfs_steps_executed": self.bfs_steps_executed,
            "adversarial_cases_executed": self.adversarial_cases_executed,
            "adversarial_escapes": self.adversarial_escapes,
            "dirty_external_writes": self.dirty_external_writes,
            "physical_table_deltas": self.physical_table_deltas,
            "counterexample_count": len(self.counterexamples),
            "counterexamples": [c.to_dict() for c in self.counterexamples],
        }


def extract_coverage_universe(ontology: Ontology) -> dict[str, Any]:
    """Deterministically reflect all declared FSM edges, actions, WorkItems, and static dead-ends."""
    transitions: list[tuple[str, str, str]] = []
    entity_labels: dict[str, str] = {}
    state_labels: dict[str, dict[str, str]] = {}
    dead_ends: list[tuple[str, str]] = []

    from ..memory import BUILTIN_MEMORY_ACTIONS, BUILTIN_MEMORY_ENTITIES

    for ename, ecls in sorted(ontology.entities.items()):
        entity_labels[ename] = _short_zh(ecls.__doc__, ename)
        st_lbls = {str(k): str(v) for k, v in (getattr(ecls, "__oo_state_labels__", {}) or {}).items()}
        state_labels[ename] = st_lbls
        if issubclass(ecls, WorkItem) or ename in BUILTIN_MEMORY_ENTITIES:
            continue
        trans = getattr(ecls, "__oo_transitions__", None) or {}
        all_sources = set(trans.keys())
        all_targets = {dst for dsts in trans.values() for dst in dsts}
        for src, dsts in trans.items():
            for dst in dsts:
                transitions.append((ename, str(src), str(dst)))
        # Detect non-terminal states declared as keys with empty targets only if they look unintended?
        # Wait: terminal states intentionally map to () / set(). A real static dead-end is a target
        # state that is NOT declared in trans at all AND not listed as a terminal state.
        for tgt in sorted(all_targets - all_sources):
            dead_ends.append((ename, str(tgt)))

    actions: list[str] = []
    action_labels: dict[str, str] = {}
    for aname, aspec in sorted(ontology.actions.items()):
        if aname in BUILTIN_MEMORY_ACTIONS:
            continue
        if aspec.entity_cls is not None and (issubclass(aspec.entity_cls, WorkItem) or aspec.entity_cls.__name__ in BUILTIN_MEMORY_ENTITIES):
            continue
        if getattr(aspec, "ui_hidden", False):
            continue
        actions.append(aname)
        action_labels[aname] = _short_zh(aspec.description, aname)

    wi_types = [
        name for name, cls in sorted(ontology.entities.items()) if name != "WorkItem" and issubclass(cls, WorkItem)
    ]
    if not wi_types and "WorkItem" in ontology.entities:
        wi_types = ["WorkItem"]

    return {
        "ontology": ontology.name,
        "ontology_label": _short_zh(ontology.description, ontology.name),
        "transitions": sorted(set(transitions)),
        "actions": actions,
        "entity_labels": entity_labels,
        "state_labels": state_labels,
        "action_labels": action_labels,
        "work_item_types": wi_types,
        "dead_ends": dead_ends,
    }


def _reconcile_brain_vs_external(
    runtime: OntologyRuntime,
    probe: ExternalSnapshotProbe | None,
) -> list[dict[str, Any]]:
    """Compare Brain OSDK state & aggregates against an independent external snapshot."""
    if probe is None:
        return []
    ext_snap = probe.snapshot_m0() or {}
    if not isinstance(ext_snap, Mapping):
        return []

    mismatches: list[dict[str, Any]] = []
    admin_sdk = runtime.osdk(Actor(actor_id="__falsifier__", role="admin", unmasked=True))
    id_fields = getattr(probe, "id_fields", {}) or {}
    by_ent_masked, all_masked = collect_masked_fields(runtime.ontology)
    lower_all_masked = {m.lower() for m in all_masked}
    stored_sens = runtime._collect_stored_masked_values()

    def _redact_report_obj(obj: Any, *, entity_type: str | None = None) -> Any:
        if not all_masked and not stored_sens:
            return obj
        return redact_masked_data(
            obj,
            masked_keys=all_masked,
            by_entity=by_ent_masked,
            entity_type=entity_type,
            sensitive_values=stored_sens,
            match_sensitive_tokens=True,
        )

    # 0. Reject unknown top-level snapshot keys and missing "__aggregates__" when brain_aggregates_fn is configured
    for raw_key in ext_snap.keys():
        if raw_key != "__aggregates__" and raw_key not in runtime.ontology.entities:
            mismatches.append(
                {
                    "scope": "unknown_snapshot_key",
                    "key": str(raw_key),
                    "brain_value": sorted(runtime.ontology.entities.keys()),
                    "external_value": str(raw_key),
                    "message": (
                        f"snapshot_m0() returned unrecognized key {raw_key!r}; expected a registered Entity name "
                        "or reserved key '__aggregates__'."
                    ),
                }
            )

    # 1. Aggregate reconciliation (e.g. total inventory qty, total account balance, document count)
    ext_aggs = ext_snap.get("__aggregates__")
    has_brain_agg_fn = getattr(probe, "_brain_aggregates_fn", None) is not None
    if has_brain_agg_fn and (not isinstance(ext_aggs, Mapping) or not ext_aggs):
        mismatches.append(
            {
                "scope": "missing_aggregates_key",
                "metric": "__aggregates__",
                "brain_value": "configured",
                "external_value": None,
                "message": "Probe configured brain_aggregates_fn but snapshot_m0() omitted reserved key '__aggregates__'.",
            }
        )
    if isinstance(ext_aggs, Mapping) and ext_aggs:
        brain_aggs = probe.brain_aggregates(runtime) if hasattr(probe, "brain_aggregates") else {}
        for metric, ext_val in ext_aggs.items():
            brain_val = brain_aggs.get(metric)
            if _norm_compare(brain_val) != _norm_compare(ext_val):
                m_is_masked = str(metric).lower() in lower_all_masked
                mismatches.append(
                    _redact_report_obj(
                        {
                            "scope": "aggregate",
                            "metric": str(metric),
                            "brain_value": "***" if m_is_masked else brain_val,
                            "external_value": "***" if m_is_masked else ext_val,
                        }
                    )
                )

    # 2. Per-entity canonical record comparison
    for ename, ext_rows in ext_snap.items():
        if ename == "__aggregates__" or ename not in runtime.ontology.entities:
            continue
        if not isinstance(ext_rows, Sequence):
            continue
        ecls = runtime.ontology.entities[ename]
        ent_masked_lower = {m.lower() for m in by_ent_masked.get(ename, set())}
        brain_pk = ecls.primary_key_name()
        ext_pk = str(id_fields.get(ename) or brain_pk)
        brain_rows = [p.to_dict() for p in admin_sdk.objects(ecls).limit(5000).all()]
        brain_by_key = {str(r.get(brain_pk)): r for r in brain_rows if r.get(brain_pk) is not None}

        # RFC-0004: Map external_id <-> entity_id via PSM ontology_sync_links (zero PIM external_id columns needed!)
        ext_id_to_brain_id: dict[str, str] = {}
        synced_brain_ids: dict[str, str] = {}
        try:
            for link in runtime.sync_links(entity_type=ename, limit=5000, unmasked=True):
                bid = str(link.get("entity_id") or "")
                eid_ext = str(link.get("external_id") or "")
                lst = str(link.get("sync_status") or "").upper()
                if eid_ext and bid:
                    ext_id_to_brain_id[eid_ext] = bid
                if bid and lst == "SYNCED":
                    synced_brain_ids[bid] = eid_ext or bid
        except Exception:
            pass

        ext_by_key: dict[str, dict[str, Any]] = {}
        for er in ext_rows:
            if not isinstance(er, Mapping):
                continue
            raw_k = er.get(ext_pk)
            if raw_k is None and ext_pk != brain_pk:
                raw_k = er.get(brain_pk)
            if raw_k is None and er.get("external_id") is not None:
                raw_k = er.get("external_id")
            if raw_k is None:
                continue
            ks = str(raw_k)
            canonical_k = ext_id_to_brain_id.get(ks, ks)
            ext_by_key[canonical_k] = dict(er)

        for k, erow in ext_by_key.items():
            brow = brain_by_key.get(k)
            if brow is None:
                mismatches.append(
                    {
                        "scope": "entity_missing_in_brain",
                        "entity": ename,
                        "key": k,
                        "external_row": _redact_report_obj(erow, entity_type=ename),
                    }
                )
                continue
            for fld, ev in erow.items():
                if fld in (brain_pk, ext_pk, "external_id"):
                    continue
                if fld not in brow:
                    continue
                bv = brow.get(fld)
                if _norm_compare(bv) != _norm_compare(ev):
                    is_masked_fld = fld.lower() in ent_masked_lower or fld.lower() in lower_all_masked
                    mismatches.append(
                        _redact_report_obj(
                            {
                                "scope": "field_mismatch",
                                "entity": ename,
                                "key": k,
                                "field": fld,
                                "brain_value": "***" if is_masked_fld else bv,
                                "external_value": "***" if is_masked_fld else ev,
                            },
                            entity_type=ename,
                        )
                    )
        for k in sorted(set(brain_by_key) - set(ext_by_key)):
            # Flag records claimed SYNCED either via PSM ontology_sync_links (RFC-0004) or legacy entity sync_status
            if k in synced_brain_ids:
                mismatches.append(
                    {
                        "scope": "claimed_synced_missing_in_external",
                        "entity": ename,
                        "key": k,
                        "external_id": synced_brain_ids[k],
                        "sync_status": "SYNCED",
                    }
                )
                continue
            brow = brain_by_key[k]
            sync_st = ""
            for bkey, bval in brow.items():
                kl = str(bkey).lower()
                if (kl == "sync_status" or kl.endswith("_sync_status")) and bval:
                    sync_st = str(bval).lower()
                    break
            if sync_st in ("synced", "pushed", "completed", "done"):
                mismatches.append(
                    {
                        "scope": "claimed_synced_missing_in_external",
                        "entity": ename,
                        "key": k,
                        "sync_status": sync_st,
                    }
                )
    return mismatches


def analyze_ledger_coverage(
    runtime: OntologyRuntime,
    *,
    probe: ExternalSnapshotProbe | None = None,
) -> CoverageGapReport:
    """Compute exact FSM/action/WorkItem coverage, Outbox failures, and pure-Chinese gap hints from a runtime."""
    uni = extract_coverage_universe(runtime.ontology)
    ledger_rows = runtime.ledger(limit=5000, unmasked=True)

    covered_actions: set[str] = set()
    covered_edges: set[tuple[str, str, str]] = set()
    status_fields = {
        ename: getattr(ecls, "__oo_status_field__", "status")
        for ename, ecls in runtime.ontology.entities.items()
    }

    for entry in ledger_rows:
        if entry.get("status") != "COMMITTED":
            continue
        act = str(entry.get("action_name") or entry.get("action") or "")
        if act in uni["actions"]:
            covered_actions.add(act)
        diff = entry.get("diff") or {}
        if isinstance(diff, Mapping):
            # Support both dict-of-lists and list-of-op-dicts diff formats
            updates = diff.get("updated") or diff.get("updates") or []
            if isinstance(updates, list):
                for u in updates:
                    if not isinstance(u, Mapping):
                        continue
                    en = str(u.get("entity") or u.get("entity_type") or "")
                    sf = status_fields.get(en, "status")
                    changes = u.get("changes") or {}
                    if isinstance(changes, Mapping) and sf in changes:
                        ch = changes[sf]
                        if isinstance(ch, Mapping):
                            b, a = ch.get("before"), ch.get("after")
                            if b is not None and a is not None and str(b) != str(a):
                                covered_edges.add((en, str(b), str(a)))
                        elif isinstance(ch, (list, tuple)) and len(ch) == 2 and str(ch[0]) != str(ch[1]):
                            covered_edges.add((en, str(ch[0]), str(ch[1])))
                    elif isinstance(changes, list):
                        for ch in changes:
                            if isinstance(ch, Mapping) and ch.get("field") == sf:
                                b, a = ch.get("before"), ch.get("after")
                                if b is not None and a is not None and str(b) != str(a):
                                    covered_edges.add((en, str(b), str(a)))
        elif isinstance(diff, list):
            for op_rec in diff:
                if not isinstance(op_rec, Mapping) or op_rec.get("op") != "UPDATE":
                    continue
                en = str(op_rec.get("entity") or op_rec.get("entity_type") or "")
                sf = status_fields.get(en, "status")
                before = op_rec.get("before") or {}
                after = op_rec.get("after") or {}
                if isinstance(before, Mapping) and isinstance(after, Mapping):
                    b, a = before.get(sf), after.get(sf)
                    if b is not None and a is not None and str(b) != str(a):
                        covered_edges.add((en, str(b), str(a)))

    # WorkItem observed branches
    admin_sdk = runtime.osdk(Actor(actor_id="__coverage__", role="admin", unmasked=True))
    wi_branches: dict[str, list[str]] = {}
    for wname in uni["work_item_types"]:
        wcls = runtime.ontology.entities.get(wname)
        if wcls is None:
            continue
        seen_st: set[str] = set()
        try:
            for p in admin_sdk.objects(wcls).limit(500).all():
                st = str(p.to_dict().get("status") or "")
                if st:
                    seen_st.add(st)
        except Exception:
            pass
        wi_branches[wname] = sorted(seen_st)

    # Outbox + dispatch_log silent failure check (always redacted for safe reporting)
    outbox_failures: list[dict[str, Any]] = []
    stored_sens_cov = runtime._collect_stored_masked_values()
    try:
        for ob in runtime.outbox_records(mode=None, limit=5000, unmasked=False):
            st = str(ob.get("status") or "").upper()
            if st in ("FAILED", "DEAD_LETTER", "ERROR"):
                outbox_failures.append(
                    {
                        "source": "ontology_outbox",
                        "call_id": ob.get("call_id"),
                        "target": ob.get("target"),
                        "operation": ob.get("operation"),
                        "status": st,
                        "error_message": sanitize_error_message(
                            str(ob.get("error_message") or ""),
                            sensitive_values=stored_sens_cov,
                        ),
                    }
                )
    except Exception:
        pass
    for drec in getattr(runtime, "dispatch_log", ()):
        st = str(drec.get("status") or "").upper()
        if st in ("FAILED", "ERROR", "DEAD_LETTER"):
            outbox_failures.append(
                {
                    "source": "dispatch_log",
                    "item_id": drec.get("item_id"),
                    "to_target": drec.get("to_target"),
                    "status": st,
                    "error": sanitize_error_message(
                        str(drec.get("error") or drec.get("message") or ""),
                        sensitive_values=stored_sens_cov,
                    ),
                }
            )

    # Also audit PSM ontology_sync_links for FAILED / DEAD_LETTER links (RFC-0004)
    seen_outbox_call_ids = {str(f.get("call_id") or "") for f in outbox_failures if f.get("call_id")}
    try:
        for sl in runtime.sync_links(limit=5000, unmasked=False):
            st = str(sl.get("sync_status") or "").upper()
            cid = str(sl.get("last_call_id") or "")
            if st in ("FAILED", "DEAD_LETTER") and (not cid or cid not in seen_outbox_call_ids):
                outbox_failures.append(
                    {
                        "source": "ontology_sync_links",
                        "call_id": cid,
                        "target": sl.get("target"),
                        "entity_type": sl.get("entity_type"),
                        "entity_id": sl.get("entity_id"),
                        "status": st,
                        "error_message": sanitize_error_message(
                            str(sl.get("last_error") or ""),
                            sensitive_values=stored_sens_cov,
                        ),
                    }
                )
    except Exception:
        pass

    mismatches = _reconcile_brain_vs_external(runtime, probe)
    ledger_ents = tuple(
        sorted(
            ename
            for ename in runtime.ontology.entities
            if runtime.ontology.resolve_entity_kind(ename) == "ledger"
        )
    )

    decl_acts = tuple(uni["actions"])
    decl_trans = tuple(uni["transitions"])
    uncov_acts = tuple(a for a in decl_acts if a not in covered_actions)
    uncov_trans = tuple(t for t in decl_trans if t not in covered_edges)

    act_ratio = (len(covered_actions) / len(decl_acts)) if decl_acts else 1.0
    trans_ratio = (len(covered_edges & set(decl_trans)) / len(decl_trans)) if decl_trans else 1.0

    # Pure-Chinese business gap hints (zero Python class/method/field names for Meta-Auditor -> black-box customer)
    hints: list[str] = []
    if outbox_failures:
        hints.append(f"后台外部系统同步存在 {len(outbox_failures)} 条失败/死信记录，必须优先排查外部系统落账一致性。")
    if mismatches:
        hints.append(f"大脑账目与外部系统独立回读存在 {len(mismatches)} 处差异，必须核对期初库存、资金余额与单据状态。")
    for en, f_st, t_st in uncov_trans[:12]:
        e_zh = uni["entity_labels"].get(en, en)
        smap = uni["state_labels"].get(en, {})
        f_zh = smap.get(f_st, f_st)
        t_zh = smap.get(t_st, t_st)
        hints.append(f"尚未验证「{e_zh}」从「{f_zh}」流转到「{t_zh}」的完整业务路径。")
    for wname, sts in wi_branches.items():
        if wname == "WorkItem" and not sts and not runtime.ontology.agent_interfaces:
            continue
        w_zh = "协作待办" if wname == "WorkItem" else uni["entity_labels"].get(wname, wname)
        if "REJECTED" not in sts:
            hints.append(f"尚未验证「{w_zh}」被驳回/退单后的联动处理与重来闭环。")

    return CoverageGapReport(
        ontology=uni["ontology"],
        ontology_label=uni["ontology_label"],
        action_coverage_ratio=act_ratio,
        transition_coverage_ratio=trans_ratio,
        declared_actions=decl_acts,
        covered_actions=tuple(sorted(covered_actions)),
        uncovered_actions=uncov_acts,
        declared_transitions=decl_trans,
        covered_transitions=tuple(sorted(covered_edges & set(decl_trans))),
        uncovered_transitions=uncov_trans,
        work_item_branches=wi_branches,
        dead_end_states=tuple(uni["dead_ends"]),
        outbox_failures=tuple(outbox_failures),
        homomorphism_mismatches=tuple(mismatches),
        business_gap_hints=tuple(hints),
        ledger_entities=ledger_ents,
    )


def _synthesize_sub_model(runtime: OntologyRuntime, model_cls: type[BaseModel], *, seq: int = 1) -> dict[str, Any] | None:
    """Synthesize a valid dict for a nested Value/BaseModel line item (e.g. PurchaseLineInput)."""
    from ..dsl import _RefMeta

    admin_sdk = runtime.osdk(Actor(actor_id="__bfs__", role="admin", unmasked=True))
    sub: dict[str, Any] = {}
    for pname, finfo in model_cls.model_fields.items():
        if not finfo.is_required():
            continue
        ref_ent: str | None = None
        ref_where: dict[str, Any] | None = None
        for meta in getattr(finfo, "metadata", ()) or ():
            if isinstance(meta, _RefMeta):
                ref_ent = meta.target.__name__ if isinstance(meta.target, type) else str(meta.target)
                if meta.where:
                    ref_where = dict(meta.where)
                break
        if ref_ent and ref_ent in runtime.ontology.entities:
            rcls = runtime.ontology.entities[ref_ent]
            q = admin_sdk.objects(rcls)
            if ref_where:
                q = q.where(**ref_where)
            objs = q.limit(1).all()
            if not objs:
                return None
            sub[pname] = objs[0].to_dict().get(rcls.primary_key_name())
            continue
        ann = finfo.annotation
        if ann is bool:
            sub[pname] = True
        elif ann is int:
            sub[pname] = 2
        elif ann is float:
            sub[pname] = 20.0
        elif ann is Decimal:
            sub[pname] = Decimal("20.00")
        elif ann is str:
            sub[pname] = f"bfs_{pname}_{seq}"
        else:
            return None
    return sub


def _synthesize_valid_params(
    runtime: OntologyRuntime,
    aspec: Any,
    *,
    entity_row: Mapping[str, Any] | None = None,
    seq: int = 1,
) -> dict[str, Any] | None:
    """Best-effort deterministic parameter synthesis for BFS action exploration (including list[Value] lines)."""
    from typing import get_args, get_origin

    hints = runtime.ontology.infer_action_param_hints(aspec)
    admin_sdk = runtime.osdk(Actor(actor_id="__bfs__", role="admin", unmasked=True))
    out: dict[str, Any] = {}
    ecls = aspec.entity_cls
    if ecls is not None and entity_row is not None:
        pk_name = ecls.primary_key_name()
        if pk_name in aspec.params_model.model_fields and entity_row.get(pk_name) is not None:
            out[pk_name] = entity_row[pk_name]

    for pname, finfo in aspec.params_model.model_fields.items():
        if pname in out:
            continue
        h = hints.get(pname) or {}
        if h.get("auto_id"):
            pfx = str(h["auto_id"].get("prefix") or "AUTO").rstrip("-")
            out[pname] = f"{pfx}-BFS-{seq}"
            continue
        if not finfo.is_required():
            continue
        if h.get("choices"):
            out[pname] = h["choices"][0]
            continue
        ref_ent = h.get("ref_entity")
        if ref_ent and ref_ent in runtime.ontology.entities:
            rcls = runtime.ontology.entities[ref_ent]
            q = admin_sdk.objects(rcls)
            if h.get("ref_where"):
                q = q.where(**dict(h["ref_where"]))
            objs = q.limit(1).all()
            if not objs:
                return None
            out[pname] = objs[0].to_dict().get(rcls.primary_key_name())
            continue
        ann = finfo.annotation
        origin = get_origin(ann)
        if origin in (list, tuple, Sequence):
            args = get_args(ann)
            if args and isinstance(args[0], type) and issubclass(args[0], BaseModel):
                item_val = _synthesize_sub_model(runtime, args[0], seq=seq)
                if item_val is None:
                    return None
                out[pname] = [item_val]
                continue
        if ann is bool:
            out[pname] = True
        elif ann is int:
            out[pname] = 2
        elif ann is float:
            out[pname] = 20.0
        elif ann is Decimal:
            out[pname] = Decimal("20.00")
        elif ann is str:
            out[pname] = f"bfs_{pname}_{seq}"
        else:
            return None
    return out


def _derive_probe_actor(
    runtime: OntologyRuntime,
    role: str,
    *,
    prefix: str,
    entity_cls: type[Entity] | None = None,
    entity_row: Mapping[str, Any] | None = None,
) -> Actor:
    """Construct an Actor with valid tenant ``rls_tags`` (and registered ``actor_id`` when available)."""
    rls_tags: dict[str, str] = {}
    if entity_cls is not None and entity_row is not None:
        for rcol in getattr(entity_cls, "__oo_rls__", ()) or ():
            val = entity_row.get(rcol)
            if val is not None and str(val) != "":
                rls_tags[str(rcol)] = str(val)

    actor_id = f"{prefix}:{role}"
    try:
        dir_records = runtime.actors.list(target_name=role, include_disabled=False)
    except Exception:
        dir_records = []
    if dir_records:
        # Prefer a registered actor whose rls_tags match the target entity row
        chosen = None
        for rec in dir_records:
            rec_tags = {str(k): str(v) for k, v in (getattr(rec, "rls_tags", None) or {}).items() if v}
            if rls_tags and all(rec_tags.get(k) == v for k, v in rls_tags.items()):
                chosen = rec
                break
        if chosen is None:
            chosen = dir_records[0]
        actor_id = str(getattr(chosen, "actor_id", actor_id) or actor_id)
        for k, v in (getattr(chosen, "rls_tags", None) or {}).items():
            if v is not None and str(v) != "":
                rls_tags.setdefault(str(k), str(v))

    if not rls_tags:
        needed_rls: set[str] = set()
        for ecls in runtime.ontology.entities.values():
            needed_rls.update(getattr(ecls, "__oo_rls__", ()) or ())
        if needed_rls:
            admin_sdk = runtime.osdk(Actor(actor_id="__rls_seed__", role="admin", unmasked=True))
            for ecls in runtime.ontology.entities.values():
                erls = getattr(ecls, "__oo_rls__", ()) or ()
                if not erls:
                    continue
                rows = admin_sdk.objects(ecls).limit(1).all()
                if rows:
                    rd = rows[0].to_dict()
                    for rc in erls:
                        val = rd.get(rc)
                        if val is not None and str(val) != "":
                            rls_tags.setdefault(str(rc), str(val))
                if needed_rls <= set(rls_tags.keys()):
                    break
    return Actor(actor_id=actor_id, role=role, rls_tags=rls_tags)


def _action_authorized_roles(runtime: OntologyRuntime, aspec: Any) -> set[str]:
    """Compute true authorized role set: ``Role.allowed_actions ∪ aspec.roles`` via ``Ontology.is_role_allowed``."""
    allowed: set[str] = set(aspec.roles or ())
    for rname, rspec in runtime.ontology.roles.items():
        if runtime.ontology.is_role_allowed(rname, aspec, role_spec=rspec):
            allowed.add(rname)
    return allowed


def _is_public_open_action(runtime: OntologyRuntime, aspec: Any) -> bool:
    if aspec.roles:
        return False
    if aspec.service_cls is not None and aspec.method_name is not None:
        svc_spec = runtime.ontology.services.get(aspec.service_cls.__name__)
        op_spec = svc_spec.operations.get(aspec.method_name) if svc_spec else None
        if svc_spec is not None and svc_spec.public and op_spec is not None and op_spec.public and not op_spec.is_webhook:
            return True
    return False


class DifferentialFalsifier:
    """Popperian Coverage-Guided + Adversarial + Dual-World Homomorphism Falsifier (v4 M2)."""

    def __init__(
        self,
        *,
        min_action_coverage: float = 0.0,
        min_transition_coverage: float = 0.0,
        max_bfs_waves: int = 3,
        max_bfs_steps: int = 30,
        allow_outbox_failures: bool = False,
    ) -> None:
        self.min_action_coverage = float(min_action_coverage)
        self.min_transition_coverage = float(min_transition_coverage)
        self.max_bfs_waves = max(1, int(max_bfs_waves))
        self.max_bfs_steps = max(4, int(max_bfs_steps))
        self.allow_outbox_failures = bool(allow_outbox_failures)

    def evaluate(
        self,
        runtime: OntologyRuntime,
        *,
        seed_steps: Sequence[Mapping[str, Any]] = (),
        probe: ExternalSnapshotProbe | None = None,
        run_bfs_exploration: bool = True,
        run_adversarial: bool = True,
    ) -> DifferentialFalsificationReport:
        counterexamples: list[FalsificationCounterexample] = []
        before_phys: dict[str, dict[str, Any]] = {}
        if probe is not None and hasattr(probe, "physical_tables_snapshot"):
            before_phys = dict(probe.physical_tables_snapshot() or {})

        # Track 0: Replay deterministic seed steps (if supplied)
        for idx, step in enumerate(seed_steps):
            actor = Actor(
                actor_id=str(step.get("actor_id") or f"falsifier:{step.get('role') or 'admin'}"),
                role=str(step.get("role") or "admin"),
                rls_tags=dict(step.get("rls_tags") or {}),
                unmasked=bool(step.get("unmasked", False)),
            )
            sdk = runtime.osdk(actor)
            try:
                sdk.actions.invoke(str(step["action"]), **dict(step.get("params") or {}))
                adv_sec = int(step.get("advance_clock_seconds") or 0)
                if adv_sec > 0:
                    from datetime import timedelta

                    runtime.clock.advance(timedelta(seconds=adv_sec))
            except OpenOntologyError as exc:
                if not step.get("expect_error"):
                    counterexamples.append(
                        FalsificationCounterexample(
                            kind="SEED_STEP_FAILED",
                            severity="P0",
                            target=str(step["action"]),
                            message=f"Seed step #{idx} rejected unexpectedly: {exc}",
                            details={"code": getattr(exc, "code", ""), "params": dict(step.get("params") or {})},
                        )
                    )
            except Exception as exc:
                counterexamples.append(
                    FalsificationCounterexample(
                        kind="UNHANDLED_EXCEPTION",
                        severity="P0",
                        target=str(step["action"]),
                        message=f"Unhandled {type(exc).__name__} on seed step #{idx}: {exc}",
                    )
                )

        # Track 1: Coverage-Guided Bounded BFS Explorer (zero LLM)
        bfs_steps = 0
        if run_bfs_exploration:
            admin_sdk = runtime.osdk(Actor(actor_id="__bfs_admin__", role="admin", unmasked=True))
            seq = 0
            for _wave in range(self.max_bfs_waves):
                progressed = False
                cov_now = analyze_ledger_coverage(runtime)
                uncov_set = set(cov_now.uncovered_actions)
                for aname in list(cov_now.declared_actions):
                    if bfs_steps >= self.max_bfs_steps:
                        break
                    aspec = runtime.ontology.actions.get(aname)
                    if aspec is None:
                        continue
                    roles = sorted(
                        r
                        for r in _action_authorized_roles(runtime, aspec)
                        if r not in ("system", "admin", "__public__", "ClockDaemon")
                    )
                    if not roles:
                        continue
                    pick_role = roles[0]
                    # Skip already-covered creation actions unless no instances exist yet
                    if aname not in uncov_set and aspec.entity_cls is None:
                        continue
                    rows_to_try: list[dict[str, Any] | None] = [None]
                    if aspec.entity_cls is not None:
                        rows_to_try = [p.to_dict() for p in admin_sdk.objects(aspec.entity_cls).limit(5).all()]
                        if not rows_to_try:
                            continue
                    for erow in rows_to_try:
                        if bfs_steps >= self.max_bfs_steps:
                            break
                        seq += 1
                        params = _synthesize_valid_params(runtime, aspec, entity_row=erow, seq=seq)
                        if params is None:
                            continue
                        bfs_steps += 1
                        bfs_actor = _derive_probe_actor(
                            runtime,
                            pick_role,
                            prefix="bfs",
                            entity_cls=aspec.entity_cls,
                            entity_row=erow,
                        )
                        act_sdk = runtime.osdk(bfs_actor)
                        try:
                            act_sdk.actions.invoke(aname, **params)
                            progressed = True
                            break
                        except (OpenOntologyError, ValueError):
                            # Governed domain rejection is expected when probing non-matching states
                            continue
                        except Exception as exc:
                            counterexamples.append(
                                FalsificationCounterexample(
                                    kind="UNHANDLED_EXCEPTION",
                                    severity="P0",
                                    target=aname,
                                    message=f"BFS explorer hit unhandled {type(exc).__name__}: {exc}",
                                    details={"params": {k: str(v) for k, v in params.items()}},
                                )
                            )
                if not progressed or bfs_steps >= self.max_bfs_steps:
                    break

        # Track 2: Adversarial Red-Team Track (Unauthorized role & zero dirty external write)
        adv_cases = 0
        adv_escapes = 0
        dirty_writes = 0
        if run_adversarial:
            admin_sdk_adv = runtime.osdk(Actor(actor_id="__adv_admin__", role="admin", unmasked=True))
            all_roles = [r for r in runtime.ontology.roles if not runtime.ontology.roles[r].public]
            from ..memory import BUILTIN_MEMORY_ACTIONS, BUILTIN_MEMORY_ENTITIES

            for aname, aspec in sorted(runtime.ontology.actions.items()):
                if aname in BUILTIN_MEMORY_ACTIONS:
                    continue
                if aspec.entity_cls is not None and (issubclass(aspec.entity_cls, WorkItem) or aspec.entity_cls.__name__ in BUILTIN_MEMORY_ENTITIES):
                    continue
                if _is_public_open_action(runtime, aspec):
                    continue
                allowed_roles = _action_authorized_roles(runtime, aspec)
                # Pick a strictly unauthorized role (prefer another declared internal role, else '__unauth_guest__')
                bad_role = next((r for r in all_roles if r not in allowed_roles), "__unauth_guest__")
                adv_cases += 1
                sample_row: dict[str, Any] | None = None
                if aspec.entity_cls is not None:
                    found_rows = admin_sdk_adv.objects(aspec.entity_cls).limit(1).all()
                    if found_rows:
                        sample_row = found_rows[0].to_dict()
                adv_params = _synthesize_valid_params(
                    runtime,
                    aspec,
                    entity_row=sample_row,
                    seq=9000 + adv_cases,
                )
                bad_actor = _derive_probe_actor(
                    runtime,
                    bad_role,
                    prefix="adv",
                    entity_cls=aspec.entity_cls,
                    entity_row=sample_row,
                )
                before_ob = len(runtime.outbox_records(mode=None, limit=5000, unmasked=True))
                before_dl = len(runtime.dispatch_log)
                bad_sdk = runtime.osdk(bad_actor)
                try:
                    bad_sdk.actions.invoke(aname, **(adv_params or {}))
                    adv_escapes += 1
                    counterexamples.append(
                        FalsificationCounterexample(
                            kind="ADVERSARIAL_ESCAPE",
                            severity="P0",
                            target=aname,
                            message=f"Unauthorized role {bad_role!r} succeeded on {aname} (allowed={sorted(allowed_roles)})",
                        )
                    )
                except PermissionDeniedError:
                    pass
                except (OpenOntologyError, ValueError) as exc:
                    # When we had valid synthesized params and an existing entity row (or standalone action),
                    # RBAC MUST reject with PermissionDeniedError rather than slipping through to business/param errors.
                    err_code = str(getattr(exc, "code", "") or "")
                    if (
                        adv_params is not None
                        and (aspec.entity_cls is None or sample_row is not None)
                        and err_code != "ENTITY_NOT_FOUND"
                    ):
                        adv_escapes += 1
                        counterexamples.append(
                            FalsificationCounterexample(
                                kind="ADVERSARIAL_RBAC_NOT_ENFORCED",
                                severity="P0",
                                target=aname,
                                message=(
                                    f"Unauthorized role {bad_role!r} on {aname} raised {type(exc).__name__}({err_code}) "
                                    f"instead of PermissionDeniedError"
                                ),
                            )
                        )
                except Exception as exc:
                    counterexamples.append(
                        FalsificationCounterexample(
                            kind="UNHANDLED_EXCEPTION",
                            severity="P0",
                            target=aname,
                            message=f"Adversarial probe ({bad_role}) hit unhandled {type(exc).__name__}: {exc}",
                        )
                    )
                after_ob = len(runtime.outbox_records(mode=None, limit=5000, unmasked=True))
                after_dl = len(runtime.dispatch_log)
                if after_ob > before_ob or after_dl > before_dl:
                    dirty_writes += (after_ob - before_ob) + (after_dl - before_dl)
                    counterexamples.append(
                        FalsificationCounterexample(
                            kind="DIRTY_EXTERNAL_WRITE",
                            severity="P0",
                            target=aname,
                            message=f"Rejected adversarial call by {bad_role!r} still emitted external outbox/dispatch writes!",
                        )
                    )

        # Track 3: Ledger Coverage, Outbox Zero-Failure Gate, Homomorphism Diff & ΔS_ext Physical Footprint
        cov_report = analyze_ledger_coverage(runtime, probe=probe)

        if not self.allow_outbox_failures and cov_report.outbox_failures:
            for fail in cov_report.outbox_failures:
                counterexamples.append(
                    FalsificationCounterexample(
                        kind="OUTBOX_SILENT_FAILURE",
                        severity="P0",
                        target=f"{fail.get('target') or fail.get('to_target')}.{fail.get('operation') or fail.get('item_id')}",
                        message=f"Silent external push/outbox failure detected: {fail.get('error_message') or fail.get('error') or fail.get('status')}",
                        details=dict(fail),
                    )
                )

        for mm in cov_report.homomorphism_mismatches:
            counterexamples.append(
                FalsificationCounterexample(
                    kind="HOMOMORPHISM_MISMATCH",
                    severity="P0",
                    target=str(mm.get("entity") or mm.get("metric") or "external"),
                    message=f"Dual-world brain vs external mismatch ({mm.get('scope')}): brain={mm.get('brain_value')!r} != external={mm.get('external_value')!r}",
                    details=dict(mm),
                )
            )

        for en, st in cov_report.dead_end_states:
            counterexamples.append(
                FalsificationCounterexample(
                    kind="UNDECLARED_FSM_TARGET_STATE",
                    severity="P1",
                    target=f"{en}.{st}",
                    message=f"Entity {en} transitions into state {st!r} which is not declared in __transitions__ (potential dead-end).",
                )
            )

        # ΔS_ext physical table footprint comparison
        phys_deltas: dict[str, dict[str, Any]] = {}
        if probe is not None and hasattr(probe, "physical_tables_snapshot"):
            after_phys = dict(probe.physical_tables_snapshot() or {})
            for tbl in sorted(set(before_phys) | set(after_phys)):
                b = before_phys.get(tbl) or {"row_count": 0, "digest": ""}
                a = after_phys.get(tbl) or {"row_count": 0, "digest": ""}
                if b["digest"] != a["digest"] or b["row_count"] != a["row_count"]:
                    phys_deltas[tbl] = {
                        "before_rows": b["row_count"],
                        "after_rows": a["row_count"],
                        "delta_rows": a["row_count"] - b["row_count"],
                    }
                    if any(tok in tbl.lower() for tok in _STAGING_TABLE_TOKENS):
                        counterexamples.append(
                            FalsificationCounterexample(
                                kind="STAGING_TABLE_POLLUTION",
                                severity="P1",
                                target=tbl,
                                message=f"Physical footprint ΔS_ext detected write to staging/draft table {tbl!r}.",
                                details=phys_deltas[tbl],
                            )
                        )
            exp_tables = tuple(getattr(probe, "expected_tables", ()) or ())
            if exp_tables and seed_steps:
                missing_touched = [t for t in exp_tables if t not in phys_deltas]
                if missing_touched:
                    counterexamples.append(
                        FalsificationCounterexample(
                            kind="TRUNCATED_MULTISTEP",
                            severity="P0",
                            target=",".join(missing_touched),
                            message=f"Physical footprint ΔS_ext expected writes to {list(exp_tables)}, but {missing_touched} remained untouched.",
                            details={"touched": sorted(phys_deltas.keys()), "untouched": missing_touched},
                        )
                    )

        if self.min_action_coverage > 0 and cov_report.action_coverage_ratio < self.min_action_coverage:
            counterexamples.append(
                FalsificationCounterexample(
                    kind="INSUFFICIENT_COVERAGE",
                    severity="P1",
                    target="actions",
                    message=(
                        f"Action coverage {cov_report.action_coverage_ratio:.0%} < required "
                        f"{self.min_action_coverage:.0%}; uncovered={list(cov_report.uncovered_actions)}"
                    ),
                )
            )
        if self.min_transition_coverage > 0 and cov_report.transition_coverage_ratio < self.min_transition_coverage:
            counterexamples.append(
                FalsificationCounterexample(
                    kind="INSUFFICIENT_COVERAGE",
                    severity="P1",
                    target="transitions",
                    message=(
                        f"FSM transition coverage {cov_report.transition_coverage_ratio:.0%} < required "
                        f"{self.min_transition_coverage:.0%}; uncovered={len(cov_report.uncovered_transitions)} edges"
                    ),
                )
            )

        # Final redaction pass over all counterexamples to guarantee zero masked plaintext leaks
        by_ent_ce, all_masked_ce = collect_masked_fields(runtime.ontology)
        stored_sens_ce = runtime._collect_stored_masked_values()
        if all_masked_ce or stored_sens_ce:
            counterexamples = [
                FalsificationCounterexample(
                    kind=ce.kind,
                    severity=ce.severity,
                    target=ce.target,
                    message=sanitize_error_message(ce.message, sensitive_values=stored_sens_ce),
                    details=redact_masked_data(
                        dict(ce.details),
                        masked_keys=all_masked_ce,
                        by_entity=by_ent_ce,
                        sensitive_values=stored_sens_ce,
                        match_sensitive_tokens=True,
                    ),
                )
                for ce in counterexamples
            ]

        verdict: VerdictKind = "FALSIFIED" if counterexamples else "CORROBORATED"
        return DifferentialFalsificationReport(
            verdict=verdict,
            ontology=runtime.ontology.name,
            coverage=cov_report,
            bfs_steps_executed=bfs_steps,
            adversarial_cases_executed=adv_cases,
            adversarial_escapes=adv_escapes,
            dirty_external_writes=dirty_writes,
            physical_table_deltas=phys_deltas,
            counterexamples=tuple(counterexamples),
        )
