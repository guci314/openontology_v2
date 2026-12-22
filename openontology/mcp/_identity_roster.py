"""Lightweight Identity Directory & single-query WorkItem pending aggregation for M0 Switcher.

Used by ``M0SessionWorker`` to serve the 1-line Popover Identity Switcher without spawning
extra worker subprocesses for inactive actors.
"""

from __future__ import annotations

from typing import Any

from ..dsl import Actor, WorkItem


def _short_doc_label(doc: str | None, fallback: str) -> str:
    text = (doc or "").strip().splitlines()[0].strip() if doc else ""
    for sep in ("：", ":", "—", "（", "("):
        if sep in text:
            text = text.split(sep, 1)[0].strip()
    return text or fallback


def _collect_work_item_counts(runtime: Any) -> tuple[dict[str, int], dict[str, int], dict[str, int]]:
    """Aggregate OPEN / IN_PROGRESS WorkItems once per runtime.

    Returns ``(pool_by_target, total_by_target, personal_by_actor_id)``:
    - ``pool_by_target``: OPEN items with no assignee/claimer yet (claimable by anyone in target).
    - ``total_by_target``: all OPEN + IN_PROGRESS items targeting a role/organ.
    - ``personal_by_actor_id``: OPEN + IN_PROGRESS items explicitly assigned to or claimed by a specific actor.
    """
    pool_by_target: dict[str, int] = {}
    total_by_target: dict[str, int] = {}
    personal_by_actor: dict[str, int] = {}
    seen_ids: set[str] = set()

    wi_classes = [
        cls
        for name, cls in sorted(runtime.ontology.entities.items())
        if issubclass(cls, WorkItem)
    ]
    # Prefer concrete subclasses first so inherited WorkItem rows aren't double-counted.
    wi_classes.sort(key=lambda c: 1 if c.__name__ == "WorkItem" else 0)

    sys_sdk = runtime.osdk(Actor(actor_id="system:roster", role="system", rls_tags={}, unmasked=False))
    for wcls in wi_classes:
        for st in ("OPEN", "IN_PROGRESS"):
            try:
                rows = sys_sdk.objects(wcls).where(status=st).limit(500).all()
            except Exception:
                continue
            for proxy in rows:
                d = proxy.to_dict()
                iid = str(d.get("item_id") or "")
                if not iid or iid in seen_ids:
                    continue
                seen_ids.add(iid)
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
    runtime_module: str = "",
    db_path: str = "",
) -> dict[str, Any]:
    """Build a lightweight, grouped Role/Organ Actor Directory with accurate pending counts."""
    onto = runtime.ontology
    pool_by_tgt, total_by_tgt, personal_by_actor = _collect_work_item_counts(runtime)

    try:
        active_actors = [a for a in runtime.actors.list(include_disabled=False) if getattr(a, "status", "active") == "active"]
    except Exception:
        active_actors = []

    by_target: dict[str, list[Any]] = {}
    for rec in active_actors:
        by_target.setdefault(str(rec.target_name), []).append(rec)

    def _build_actor_rows(target_name: str, target_label: str, surface: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for rec in by_target.get(target_name, ()):
            aid = str(rec.actor_id)
            rows.append(
                {
                    "actor_id": aid,
                    "display_name": str(rec.display_name or aid),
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
                    "rls_tags": {},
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

    return {
        "ontology": onto.name,
        "ontology_label": ontology_label or _short_doc_label(onto.description, onto.name),
        "mode": mode,
        "runtime_module": runtime_module,
        "db_path": db_path,
        "internal_roles": internal_roles,
        "external_organs": external_organs,
        "has_public_portal": bool(onto.public_services or onto.public_roles),
    }


_PURCHASE_CTX_TOKENS = ("purchase", "procure", "buy", "po_", "inbound", "采购", "进货", "入库")
_SALES_CTX_TOKENS = ("sale", "sell", "sales", "so_", "outbound", "retail", "销售", "出库", "零售")
_PURCHASE_PRICE_PREF = (
    "purchase_price", "standard_purchase_price", "reference_purchase_price", "default_purchase_price",
    "cost_price", "unit_cost", "reference_price", "unit_price", "price",
)
_SALES_PRICE_PREF = (
    "retail_price", "sale_price", "standard_sale_price", "selling_price", "guide_price", "list_price",
    "reference_sale_price", "reference_price", "unit_price", "price",
)
_NEUTRAL_PRICE_PREF = ("reference_price", "unit_price", "price")
_FORBIDDEN_AUTO_PRICE_PREFIXES = ("min_", "floor_", "bottom_", "lowest_")


def select_ref_option_price(
    row: dict[str, Any],
    masked: set[str],
    *,
    explicit_price_field: str | None = None,
    action_context: str = "",
) -> Any:
    """Select an appropriate non-masked reference price for Ref dropdowns without cross-leaking purchase/sales/floor prices."""
    if explicit_price_field is not None:
        pf = str(explicit_price_field).strip()
        if not pf or pf in masked:
            return None
        val = row.get(pf)
        return val if val not in (None, "") else None

    ctx_low = (action_context or "").lower()
    is_purchase = any(tok in ctx_low for tok in _PURCHASE_CTX_TOKENS)
    is_sales = any(tok in ctx_low for tok in _SALES_CTX_TOKENS)

    if is_purchase and not is_sales:
        prefs = _PURCHASE_PRICE_PREF
        extra_tokens = ("purchase", "cost", "buy")
    elif is_sales and not is_purchase:
        prefs = _SALES_PRICE_PREF
        extra_tokens = ("retail", "sale", "sell", "guide", "list")
    else:
        prefs = _NEUTRAL_PRICE_PREF
        extra_tokens = ()

    for cand in prefs:
        if cand in masked or cand.startswith(_FORBIDDEN_AUTO_PRICE_PREFIXES):
            continue
        if cand in row and row.get(cand) not in (None, ""):
            return row.get(cand)
    if extra_tokens:
        for pf, val in row.items():
            low = pf.lower()
            if pf in masked or val in (None, "") or not low.endswith("_price"):
                continue
            if low.startswith(_FORBIDDEN_AUTO_PRICE_PREFIXES):
                continue
            if any(tok in low for tok in extra_tokens):
                return val
    return None
