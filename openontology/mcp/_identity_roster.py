"""Lightweight Identity Directory & single-query WorkItem pending aggregation for M0 Switcher.

Used by ``M0SessionWorker`` to serve the 1-line Popover Identity Switcher without spawning
extra worker subprocesses for inactive actors.
"""

from __future__ import annotations

import re
from typing import Any

from ..dsl import Actor, WorkItem
from ..runtime.security import rls_scope_matches


def _short_doc_label(doc: str | None, fallback: str) -> str:
    text = (doc or "").strip().splitlines()[0].strip() if doc else ""
    for sep in ("：", ":", "—", "（", "("):
        if sep in text:
            text = text.split(sep, 1)[0].strip()
    return text or fallback


def _collect_work_item_counts(
    runtime: Any,
    *,
    viewer_actor: Actor | None = None,
    allow_admin: bool = False,
) -> tuple[dict[str, int], dict[str, int], dict[str, int]]:
    """Aggregate OPEN / IN_PROGRESS WorkItems once per runtime, strictly scoped to ``viewer_actor``'s tenant RLS.

    Returns ``(pool_by_target, total_by_target, personal_by_actor_id)``:
    - ``pool_by_target``: OPEN items with no assignee/claimer yet (claimable by anyone in target).
    - ``total_by_target``: all OPEN + IN_PROGRESS items targeting a role/organ.
    - ``personal_by_actor_id``: OPEN + IN_PROGRESS items explicitly assigned to or claimed by a specific actor.
    """
    pool_by_target: dict[str, int] = {}
    total_by_target: dict[str, int] = {}
    personal_by_actor: dict[str, int] = {}
    seen_ids: set[str] = set()
    is_admin_viewer = bool(allow_admin and viewer_actor is not None and viewer_actor.role == "admin")
    is_unscoped_viewer = is_admin_viewer or bool(
        viewer_actor is not None
        and hasattr(runtime, "_is_rls_unscoped")
        and runtime._is_rls_unscoped(viewer_actor)
    )

    wi_classes = [
        cls
        for name, cls in sorted(runtime.ontology.entities.items())
        if issubclass(cls, WorkItem)
    ]
    # Prefer concrete subclasses first so inherited WorkItem rows aren't double-counted.
    wi_classes.sort(key=lambda c: 1 if c.__name__ == "WorkItem" else 0)

    # Query via internal admin reader so WorkItems with rls_scope are visible, then apply strict
    # per-item tenant filtering against viewer_actor (never aggregating across tenants).
    agg_sdk = runtime.osdk(Actor(actor_id="__roster_counter__", role="admin", rls_tags={}, unmasked=False))
    for wcls in wi_classes:
        rls_cols = tuple(getattr(wcls, "__oo_rls__", ()) or ())
        for st in ("OPEN", "IN_PROGRESS"):
            try:
                rows = agg_sdk.objects(wcls).where(status=st).limit(1000).all()
            except Exception:
                continue
            for proxy in rows:
                d = proxy.to_dict()
                iid = str(d.get("item_id") or "")
                if not iid or iid in seen_ids:
                    continue
                seen_ids.add(iid)
                if viewer_actor is not None and not is_unscoped_viewer:
                    scope: dict[str, Any] = {}
                    raw_scope = d.get("rls_scope")
                    if isinstance(raw_scope, dict):
                        scope.update(raw_scope)
                    for rc in rls_cols:
                        if d.get(rc) not in (None, ""):
                            scope.setdefault(rc, str(d.get(rc)))
                    if scope and not rls_scope_matches(viewer_actor, scope):
                        continue
                tgt = str(d.get("to_target") or "")
                if tgt:
                    total_by_target[tgt] = total_by_target.get(tgt, 0) + 1
                assignee = str(d.get("assignee_actor_id") or "").strip()
                claimed = str(d.get("claimed_by") or "").strip()
                owner = claimed or assignee
                if owner:
                    personal_by_actor[owner] = personal_by_actor.get(owner, 0) + 1
                elif st == "OPEN" and tgt:
                    pool_by_target[tgt] = pool_by_target.get(tgt, 0) + 1
    return pool_by_target, total_by_target, personal_by_actor


def build_identity_roster(
    runtime: Any,
    *,
    ontology_label: str,
    mode: str,
    world_id: str = "live",
    viewer_actor: Actor | None = None,
    allow_admin: bool = False,
) -> dict[str, Any]:
    """Build a lightweight, tenant-scoped Role/Organ Actor Directory with accurate pending counts (zero host paths)."""
    onto = runtime.ontology
    is_admin_viewer = bool(allow_admin and viewer_actor is not None and viewer_actor.role == "admin")
    is_unscoped_viewer = is_admin_viewer or bool(
        viewer_actor is not None
        and hasattr(runtime, "_is_rls_unscoped")
        and runtime._is_rls_unscoped(viewer_actor)
    )
    pool_by_tgt, total_by_tgt, personal_by_actor = _collect_work_item_counts(
        runtime,
        viewer_actor=viewer_actor,
        allow_admin=allow_admin,
    )

    try:
        raw_actors = [a for a in runtime.actors.list(include_disabled=False) if getattr(a, "status", "active") == "active"]
    except Exception:
        raw_actors = []

    active_actors: list[Any] = []
    for rec in raw_actors:
        rec_rls = {str(k): str(v) for k, v in (getattr(rec, "rls_tags", None) or {}).items() if v is not None and str(v) != ""}
        if viewer_actor is not None and not is_unscoped_viewer:
            if rec_rls and not rls_scope_matches(viewer_actor, rec_rls):
                continue
        active_actors.append(rec)

    by_target: dict[str, list[Any]] = {}
    for rec in active_actors:
        by_target.setdefault(str(rec.target_name), []).append(rec)

    viewer_rls = dict(viewer_actor.rls_tags) if viewer_actor is not None else {}

    def _build_actor_rows(target_name: str, target_label: str, surface: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for rec in by_target.get(target_name, ()):
            aid = str(rec.actor_id)
            ext_id = str(getattr(rec, "external_identity", "") or "")
            rows.append(
                {
                    "actor_id": aid,
                    "display_name": str(rec.display_name or aid),
                    "actor_type": str(getattr(rec, "actor_type", "human") or "human"),
                    "external_identity": ext_id,
                    "is_federated": bool(ext_id.startswith("world://")),
                    "role": target_name,
                    "role_label": target_label,
                    "surface": surface,
                    "rls_tags": dict(getattr(rec, "rls_tags", None) or {}),
                    "personal_pending": int(personal_by_actor.get(aid, 0)),
                    "is_default": False,
                }
            )
        rows.sort(key=lambda r: (-int(r["personal_pending"]), str(r["display_name"])))
        return rows

    internal_roles: list[dict[str, Any]] = []
    for rname, rspec in sorted(onto.roles.items()):
        if rspec.public:
            continue
        rlbl = _short_doc_label(rspec.description, rname)
        actors = _build_actor_rows(rname, rlbl, "role")
        internal_roles.append(
            {
                "role": rname,
                "role_label": rlbl,
                "surface": "role",
                "pool_pending": int(pool_by_tgt.get(rname, 0)),
                "total_pending": int(total_by_tgt.get(rname, 0)),
                "actors": actors,
                "default_actor": {
                    "actor_id": f"m0:{rname}",
                    "display_name": f"{rlbl}（通用视角）",
                    "role": rname,
                    "role_label": rlbl,
                    "surface": "role",
                    "rls_tags": dict(viewer_rls),
                    "personal_pending": 0,
                    "is_default": True,
                },
            }
        )

    external_organs: list[dict[str, Any]] = []
    for aname, aspec in sorted(onto.agent_interfaces.items()):
        if mode == "live" and aspec.trust != "organ":
            continue
        albl = _short_doc_label(aspec.description, aname)
        actors = _build_actor_rows(aname, albl, "mailbox")
        external_organs.append(
            {
                "role": aname,
                "role_label": albl,
                "surface": "mailbox",
                "trust": str(aspec.trust),
                "pool_pending": int(pool_by_tgt.get(aname, 0)),
                "total_pending": int(total_by_tgt.get(aname, 0)),
                "actors": actors,
                "default_actor": {
                    "actor_id": f"mailbox:{aname}",
                    "display_name": f"{albl}（通用收件箱）",
                    "role": aname,
                    "role_label": albl,
                    "surface": "mailbox",
                    "rls_tags": {},
                    "personal_pending": 0,
                    "is_default": True,
                },
            }
        )

    public_portals: list[dict[str, Any]] = []
    for rname, rspec in sorted(onto.public_roles.items()):
        rlbl = _short_doc_label(rspec.description, rname)
        public_portals.append(
            {
                "role": rname,
                "role_label": rlbl,
                "surface": "public",
                "pool_pending": 0,
                "total_pending": 0,
                "actors": [],
                "default_actor": {
                    "actor_id": f"guest:{rname}",
                    "display_name": f"{rlbl}（对外公开窗口）",
                    "actor_type": "human",
                    "role": rname,
                    "role_label": rlbl,
                    "surface": "public",
                    "rls_tags": {},
                    "personal_pending": 0,
                    "is_default": True,
                },
            }
        )
    if onto.public_services and not public_portals:
        public_portals.append(
            {
                "role": "__public__",
                "role_label": "公开服务台",
                "surface": "public",
                "pool_pending": 0,
                "total_pending": 0,
                "actors": [],
                "default_actor": {
                    "actor_id": "ext:guest",
                    "display_name": "公开服务台（对外访客入口）",
                    "actor_type": "human",
                    "role": "__public__",
                    "role_label": "公开服务台",
                    "surface": "public",
                    "rls_tags": {},
                    "personal_pending": 0,
                    "is_default": True,
                },
            }
        )

    return {
        "ontology": onto.name,
        "world_uri": str(getattr(runtime, "world_uri", "") or ""),
        "ontology_label": ontology_label or _short_doc_label(onto.description, onto.name),
        "mode": mode,
        "world_id": world_id or ("live" if mode == "live" else "sandbox"),
        "internal_roles": internal_roles,
        "external_organs": external_organs,
        "public_portals": public_portals,
        "has_public_portal": bool(onto.public_services or onto.public_roles),
    }


_INBOUND_PRICE_CTX_TOKENS = ("purchase", "procure", "buy", "po_", "inbound")
_OUTBOUND_PRICE_CTX_TOKENS = ("sale", "sell", "sales", "so_", "outbound", "retail")
_PURCHASE_PRICE_PREF = (
    "purchase_price",
    "standard_purchase_price",
    "reference_purchase_price",
    "default_purchase_price",
    "cost_price",
    "unit_cost",
    "reference_price",
    "unit_price",
    "price",
)
_SALES_PRICE_PREF = (
    "retail_price",
    "sale_price",
    "standard_sale_price",
    "selling_price",
    "guide_price",
    "list_price",
    "reference_sale_price",
    "reference_price",
    "unit_price",
    "price",
)
_NEUTRAL_PRICE_PREF = ("reference_price", "unit_price", "price")
_FORBIDDEN_PRICE_WORD_TOKENS = frozenset({"floor", "bottom", "lowest", "reserve"})
_FORBIDDEN_PRICE_SUBSTRINGS = ("min_price", "min_sale", "cost_floor")


def _is_forbidden_auto_price_field(field_name: str) -> bool:
    low = str(field_name or "").lower()
    if low.startswith(("min_", "floor_", "bottom_", "lowest_", "reserve_")):
        return True
    parts = set(re.split(r"[^a-z0-9]+", low))
    if parts & _FORBIDDEN_PRICE_WORD_TOKENS:
        return True
    return any(sub in low for sub in _FORBIDDEN_PRICE_SUBSTRINGS)


def select_ref_option_price(
    row: dict[str, Any],
    masked: set[str],
    *,
    explicit_price_field: str | None = None,
    action_context: str = "",
) -> Any:
    """Select an appropriate non-masked reference price for Ref dropdowns without leaking floor/min/masked prices."""
    if explicit_price_field is not None:
        pf = str(explicit_price_field).strip()
        if not pf or pf in masked:
            return None
        val = row.get(pf)
        return val if val not in (None, "") else None

    ctx_low = (action_context or "").lower()
    is_inbound = any(tok in ctx_low for tok in _INBOUND_PRICE_CTX_TOKENS)
    is_outbound = any(tok in ctx_low for tok in _OUTBOUND_PRICE_CTX_TOKENS)

    if is_inbound and not is_outbound:
        prefs = _PURCHASE_PRICE_PREF
        extra_tokens = ("purchase", "cost", "buy")
    elif is_outbound and not is_inbound:
        prefs = _SALES_PRICE_PREF
        extra_tokens = ("retail", "sale", "sell", "guide", "list")
    else:
        prefs = _NEUTRAL_PRICE_PREF
        extra_tokens = ()

    for cand in prefs:
        if cand in masked or _is_forbidden_auto_price_field(cand):
            continue
        if cand in row and row.get(cand) not in (None, ""):
            return row.get(cand)
    if extra_tokens:
        for pf, val in row.items():
            low = pf.lower()
            if pf in masked or val in (None, "") or not low.endswith("_price"):
                continue
            if _is_forbidden_auto_price_field(low):
                continue
            if any(tok in low for tok in extra_tokens):
                return val
    return None
