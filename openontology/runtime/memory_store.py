"""OpenOntology v4 Enterprise Dual-Memory Runtime Engine (RFC-0014).

Implements Pre-Filter RBAC/RLS/CRL access control, atomic single-PUBLISHED-per-slug
TX validation, deterministic offline lexical search (plus optional Pre-Filtered
``MemoryRetrieverAdapter`` hook), anti-rot stale detection, and progressive-disclosure
budgeted handbook projection (invariants M1-M8).
"""

from __future__ import annotations

from datetime import datetime, timezone
import re
from typing import TYPE_CHECKING, Any, Protocol, Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..dsl import Actor
from ..errors import GovernanceViolationError, InvariantError, NotFoundError, PermissionDeniedError
from ..memory import EpisodeCase, KnowledgeDoc, MemoryBudgetPolicy
from .bindings import enforce_runtime_caller_access

if TYPE_CHECKING:
    from .engine import OntologyRuntime

_TOKEN_RE = re.compile(r"[\u4e00-\u9fff]+|[a-zA-Z0-9_.-]+")


class MemoryRetrieverAdapter(Protocol):
    """Optional pluggable semantic retriever; kernel ALWAYS enforces strict Pre-Filter first (M2)."""

    def rank_docs(self, query: str, allowed_docs: Sequence[KnowledgeDoc], *, limit: int) -> list[str]: ...

    def rank_cases(self, query: str, allowed_cases: Sequence[EpisodeCase], *, limit: int) -> list[str]: ...


def _is_stale(review_by_at: datetime | None, now: datetime) -> bool:
    if review_by_at is None:
        return False
    rv = review_by_at if review_by_at.tzinfo is not None else review_by_at.replace(tzinfo=timezone.utc)
    nv = now if now.tzinfo is not None else now.replace(tzinfo=timezone.utc)
    return rv <= nv


def _role_has_action(runtime: "OntologyRuntime", role: str, action_name: str) -> bool:
    if role == "admin":
        return True
    rspec = runtime.ontology.roles.get(role)
    if rspec is None:
        return False
    return action_name in rspec.allowed_actions


def memory_permissions_for_actor(runtime: "OntologyRuntime", actor: Actor) -> dict[str, bool]:
    if actor.role == "__public__":
        return {
            "can_create_doc_draft": False,
            "can_publish_doc": False,
            "can_supersede_doc": False,
            "can_create_case_draft": False,
            "can_publish_case": False,
            "can_archive_case": False,
        }
    return {
        "can_create_doc_draft": _role_has_action(runtime, actor.role, "KnowledgeDoc.create_draft"),
        "can_publish_doc": _role_has_action(runtime, actor.role, "KnowledgeDoc.publish"),
        "can_supersede_doc": _role_has_action(runtime, actor.role, "KnowledgeDoc.supersede"),
        "can_create_case_draft": _role_has_action(runtime, actor.role, "EpisodeCase.create_draft"),
        "can_publish_case": _role_has_action(runtime, actor.role, "EpisodeCase.publish"),
        "can_archive_case": _role_has_action(runtime, actor.role, "EpisodeCase.archive"),
    }


def _rls_scope_allows_memory(runtime: "OntologyRuntime", actor: Actor, rls_scope: dict[str, str] | None) -> bool:
    """Check tenant/region/perspective isolation on KnowledgeDoc & EpisodeCase (M2).

    Empty ``rls_scope`` represents an organization-wide document/case readable by authorized roles;
    non-empty ``rls_scope`` requires exact match with ``actor.rls_tags`` unless actor is ``rls_unscoped``.
    """
    scope = rls_scope or {}
    if not scope:
        return True
    if runtime._is_rls_unscoped(actor):
        return True
    for k, v in scope.items():
        if str(actor.rls_tags.get(k, "")) != str(v):
            return False
    return True


def memory_entity_visible_to_actor(
    runtime: "OntologyRuntime",
    actor: Actor,
    entity: KnowledgeDoc | EpisodeCase,
) -> bool:
    """Single source of truth for RBAC + RLS + lifecycle visibility of memory entities (M2/M3/M4/M5)."""
    if actor.role == "admin":
        return True

    aud = [str(r).strip() for r in (getattr(entity, "audience_roles", None) or ()) if str(r).strip()]
    scope = getattr(entity, "rls_scope", None) or {}
    status = str(getattr(entity, "status", "") or "")

    if actor.role == "__public__":
        if isinstance(entity, EpisodeCase):
            return False
        return status == "PUBLISHED" and ("__public__" in aud) and (not scope)

    if not _rls_scope_allows_memory(runtime, actor, scope):
        return False

    if isinstance(entity, KnowledgeDoc):
        is_steward = _role_has_action(runtime, actor.role, "KnowledgeDoc.publish")
        can_draft = _role_has_action(runtime, actor.role, "KnowledgeDoc.create_draft")
        if status == "PUBLISHED":
            return is_steward or ("*" in aud) or (actor.role in aud)
        if status == "DRAFT":
            return is_steward or (can_draft and str(entity.created_by or "") == actor.actor_id)
        return is_steward

    if isinstance(entity, EpisodeCase):
        if "__public__" in aud:
            return False
        is_steward = _role_has_action(runtime, actor.role, "EpisodeCase.publish")
        can_draft = _role_has_action(runtime, actor.role, "EpisodeCase.create_draft")
        if status == "PUBLISHED":
            return is_steward or ("*" in aud) or (actor.role in aud)
        if status == "DRAFT":
            return is_steward or (can_draft and str(entity.created_by or "") == actor.actor_id)
        return is_steward

    return False


def validate_memory_invariants_in_tx(
    session: Session,
    new_objs: Sequence[Any],
    updated_objs: Sequence[Any],
) -> None:
    """Enforce kernel memory invariants inside the active DB transaction (RFC-0014 M1 & M3)."""
    touched_slugs: set[str] = set()
    for obj in (*new_objs, *updated_objs):
        if isinstance(obj, KnowledgeDoc):
            if obj.status == "PUBLISHED":
                touched_slugs.add(str(obj.slug or ""))
            if "__public__" in (obj.audience_roles or ()) and (obj.rls_scope or {}):
                raise InvariantError(
                    f"对外公开文档 {obj.doc_id}（__public__）不得附带内部租户 rls_scope",
                    code="PUBLIC_DOC_RLS_FORBIDDEN",
                )
        elif isinstance(obj, EpisodeCase):
            if "__public__" in (obj.audience_roles or ()):
                raise InvariantError(
                    f"安全红线禁止将情景判例 {obj.case_id} 暴露给公开访客（__public__）",
                    code="PUBLIC_EPISODE_CASE_FORBIDDEN",
                )

    if touched_slugs:
        session.flush()
        for slug in sorted(touched_slugs):
            rows = list(
                session.scalars(
                    select(KnowledgeDoc).where(
                        KnowledgeDoc.slug == slug,
                        KnowledgeDoc.status == "PUBLISHED",
                    )
                ).all()
            )
            if len(rows) > 1:
                ids = [r.doc_id for r in rows]
                raise InvariantError(
                    f"同一逻辑标识 slug={slug!r} 同时存在多份 PUBLISHED 生效规范文档：{ids}",
                    code="DUPLICATE_PUBLISHED_DOC_SLUG",
                )


def _tokenize_query(query: str) -> list[str]:
    q = str(query or "").strip().lower()
    if not q:
        return []
    toks: list[str] = []
    for m in _TOKEN_RE.findall(q):
        toks.append(m)
        # For CJK phrases >= 4 chars, add 2-char bigrams for robust Chinese substring matching
        if len(m) >= 4 and all("\u4e00" <= ch <= "\u9fff" for ch in m):
            for i in range(len(m) - 1):
                toks.append(m[i : i + 2])
    return list(dict.fromkeys(toks))


def _lexical_score(query: str, weighted_fields: Sequence[tuple[int, str]]) -> int:
    q = str(query or "").strip().lower()
    if not q:
        return 1
    score = 0
    toks = _tokenize_query(q)
    for weight, text in weighted_fields:
        low = str(text or "").lower()
        if not low:
            continue
        if q in low:
            score += weight * 5
        for t in toks:
            if t in low:
                score += weight
    return score


def _apply_optional_retriever_docs(
    runtime: "OntologyRuntime",
    query: str,
    allowed: list[KnowledgeDoc],
    *,
    limit: int,
) -> list[KnowledgeDoc]:
    retriever = getattr(runtime, "_memory_retriever", None)
    if retriever is None or not query.strip() or not allowed:
        return allowed[:limit]
    by_id = {d.doc_id: d for d in allowed}
    ranked_ids = retriever.rank_docs(query, tuple(allowed), limit=limit)
    out: list[KnowledgeDoc] = []
    seen: set[str] = set()
    for did in ranked_ids:
        # Strict Pre-Filter defense: ignore any ID not present in the authorized subset!
        if did in by_id and did not in seen:
            out.append(by_id[did])
            seen.add(did)
    return out[:limit]


def _apply_optional_retriever_cases(
    runtime: "OntologyRuntime",
    query: str,
    allowed: list[EpisodeCase],
    *,
    limit: int,
) -> list[EpisodeCase]:
    retriever = getattr(runtime, "_memory_retriever", None)
    if retriever is None or not query.strip() or not allowed:
        return allowed[:limit]
    by_id = {c.case_id: c for c in allowed}
    ranked_ids = retriever.rank_cases(query, tuple(allowed), limit=limit)
    out: list[EpisodeCase] = []
    seen: set[str] = set()
    for cid in ranked_ids:
        if cid in by_id and cid not in seen:
            out.append(by_id[cid])
            seen.add(cid)
    return out[:limit]


def _doc_summary_dict(doc: KnowledgeDoc, *, now: datetime) -> dict[str, Any]:
    return {
        "doc_id": doc.doc_id,
        "slug": doc.slug,
        "version": int(doc.version or 1),
        "title": doc.title,
        "doc_kind": doc.doc_kind,
        "governance_tier": doc.governance_tier,
        "summary": doc.summary,
        "audience_roles": list(doc.audience_roles or ()),
        "rls_scope": dict(doc.rls_scope or {}),
        "mandatory_on_dock": bool(doc.mandatory_on_dock),
        "linked_entities": list(doc.linked_entities or ()),
        "derived_from_case_ids": list(doc.derived_from_case_ids or ()),
        "supersedes_doc_id": doc.supersedes_doc_id,
        "owner_role": doc.owner_role,
        "review_by_at": doc.review_by_at.isoformat() if doc.review_by_at else None,
        "stale_warning": _is_stale(doc.review_by_at, now),
        "status": doc.status,
        "created_by": doc.created_by,
        "published_by": doc.published_by,
        "published_at": doc.published_at.isoformat() if doc.published_at else None,
        "created_at": doc.created_at.isoformat() if doc.created_at else None,
        "content_chars": len(str(doc.content_md or "")),
    }


def _case_summary_dict(case: EpisodeCase) -> dict[str, Any]:
    return {
        "case_id": case.case_id,
        "title": case.title,
        "outcome_kind": case.outcome_kind,
        "anchor_entity": case.anchor_entity,
        "anchor_id": case.anchor_id,
        "source_kind": case.source_kind,
        "source_id": case.source_id,
        "context_summary": case.context_summary,
        "decision_rationale": case.decision_rationale,
        "lesson_learned": case.lesson_learned,
        "tags": list(case.tags or ()),
        "attachments": [a.model_dump(mode="json") for a in (case.attachments or ())],
        "audience_roles": list(case.audience_roles or ()),
        "rls_scope": dict(case.rls_scope or {}),
        "consolidated_doc_ids": list(case.consolidated_doc_ids or ()),
        "status": case.status,
        "created_by": case.created_by,
        "approved_by": case.approved_by,
        "created_at": case.created_at.isoformat() if case.created_at else None,
    }


def list_memory_docs(
    runtime: "OntologyRuntime",
    actor: Actor,
    *,
    doc_kind: str = "",
    query: str = "",
    include_drafts: bool = False,
    include_superseded: bool = False,
    limit: int = 20,
) -> dict[str, Any]:
    """List or search authorized KnowledgeDocs under strict Pre-Filter RBAC+RLS+CRL."""
    if actor.role != "__public__":
        enforce_runtime_caller_access(runtime, actor)
    eff_limit = max(1, min(100, int(limit or 20)))
    kind_filter = str(doc_kind or "").strip().lower()
    q = str(query or "").strip()
    now = runtime.clock.now

    with runtime._session_factory() as session:
        all_docs = list(session.scalars(select(KnowledgeDoc)).all())

    allowed: list[KnowledgeDoc] = []
    for d in all_docs:
        if not memory_entity_visible_to_actor(runtime, actor, d):
            continue
        if d.status == "DRAFT" and not include_drafts:
            continue
        if d.status == "SUPERSEDED" and not include_superseded:
            continue
        if kind_filter and d.doc_kind != kind_filter:
            continue
        allowed.append(d)

    if getattr(runtime, "_memory_retriever", None) is not None and q:
        chosen = _apply_optional_retriever_docs(runtime, q, allowed, limit=eff_limit)
    else:
        scored: list[tuple[int, int, str, KnowledgeDoc]] = []
        for d in allowed:
            sc = _lexical_score(
                q,
                (
                    (5, d.title),
                    (4, d.slug),
                    (3, d.summary),
                    (2, " ".join(d.linked_entities or ())),
                    (1, d.content_md),
                ),
            )
            if q and sc <= 0:
                continue
            scored.append((sc, 1 if d.mandatory_on_dock else 0, d.doc_id, d))
        scored.sort(key=lambda t: (-t[0], -t[1], t[2]))
        chosen = [t[3] for t in scored[:eff_limit]]

    items = [_doc_summary_dict(d, now=now) for d in chosen]
    return {"ok": True, "count": len(items), "docs": items}


def read_memory_doc(
    runtime: "OntologyRuntime",
    actor: Actor,
    doc_id_or_slug: str,
    *,
    offset: int = 0,
    limit: int | None = None,
) -> dict[str, Any]:
    """Read an authorized KnowledgeDoc (by exact doc_id or active PUBLISHED slug) with budget pagination."""
    if actor.role != "__public__":
        enforce_runtime_caller_access(runtime, actor)
    key = str(doc_id_or_slug or "").strip()
    if not key:
        raise GovernanceViolationError("请提供规范文档编号 doc_id 或逻辑标识 slug", code="INVALID_PARAMS")
    budget: MemoryBudgetPolicy = getattr(runtime, "_memory_budget", MemoryBudgetPolicy())
    eff_offset = max(0, int(offset or 0))
    eff_limit = max(1, min(budget.max_read_doc_chars, int(limit or budget.max_read_doc_chars)))
    now = runtime.clock.now

    with runtime._session_factory() as session:
        doc = session.get(KnowledgeDoc, key)
        if doc is None:
            doc = session.scalars(
                select(KnowledgeDoc).where(KnowledgeDoc.slug == key, KnowledgeDoc.status == "PUBLISHED")
            ).first()

    if doc is None or not memory_entity_visible_to_actor(runtime, actor, doc):
        raise NotFoundError(f"未找到可查阅的规范文档 {key!r}", code="MEMORY_DOC_NOT_FOUND")

    full_md = str(doc.content_md or "")
    total_chars = len(full_md)
    chunk = full_md[eff_offset : eff_offset + eff_limit]
    truncated = (eff_offset + len(chunk)) < total_chars
    meta = _doc_summary_dict(doc, now=now)
    meta.update(
        {
            "content_md": chunk,
            "attachments": [a.model_dump(mode="json") for a in (doc.attachments or ())],
            "offset": eff_offset,
            "total_chars": total_chars,
            "truncated": truncated,
            "next_offset": (eff_offset + len(chunk)) if truncated else None,
        }
    )
    return {"ok": True, "doc": meta}


def search_episode_cases(
    runtime: "OntologyRuntime",
    actor: Actor,
    *,
    query: str = "",
    outcome_kind: str = "",
    anchor_entity: str = "",
    tag: str = "",
    include_drafts: bool = False,
    include_archived: bool = False,
    limit: int = 10,
) -> dict[str, Any]:
    """Search curated EpisodeCases under strict Pre-Filter RBAC+RLS+CRL (public strictly blocked, M3/M5)."""
    if actor.role == "__public__":
        raise PermissionDeniedError(
            "安全红线禁止公开访客检索企业内部情景判例",
            code="PUBLIC_EPISODE_CASE_FORBIDDEN",
        )
    enforce_runtime_caller_access(runtime, actor)
    eff_limit = max(1, min(100, int(limit or 10)))
    ok_filter = str(outcome_kind or "").strip().upper()
    ae_filter = str(anchor_entity or "").strip()
    tag_filter = str(tag or "").strip().lower()
    q = str(query or "").strip()

    with runtime._session_factory() as session:
        all_cases = list(session.scalars(select(EpisodeCase)).all())

    allowed: list[EpisodeCase] = []
    for c in all_cases:
        if not memory_entity_visible_to_actor(runtime, actor, c):
            continue
        if c.status == "DRAFT" and not include_drafts:
            continue
        if c.status == "ARCHIVED" and not include_archived:
            continue
        if ok_filter and c.outcome_kind != ok_filter:
            continue
        if ae_filter and c.anchor_entity != ae_filter:
            continue
        if tag_filter and tag_filter not in {str(t).lower() for t in (c.tags or ())}:
            continue
        allowed.append(c)

    if getattr(runtime, "_memory_retriever", None) is not None and q:
        chosen = _apply_optional_retriever_cases(runtime, q, allowed, limit=eff_limit)
    else:
        scored: list[tuple[int, int, str, EpisodeCase]] = []
        for c in allowed:
            sc = _lexical_score(
                q,
                (
                    (5, c.title),
                    (4, " ".join(c.tags or ())),
                    (3, c.lesson_learned),
                    (2, c.context_summary),
                    (1, c.decision_rationale),
                ),
            )
            if q and sc <= 0:
                continue
            anti_boost = 1 if c.outcome_kind == "ANTI_PATTERN" else 0
            scored.append((sc, anti_boost, c.case_id, c))
        scored.sort(key=lambda t: (-t[0], -t[1], t[2]))
        chosen = [t[3] for t in scored[:eff_limit]]

    items = [_case_summary_dict(c) for c in chosen]
    return {"ok": True, "count": len(items), "cases": items}


def read_episode_case(
    runtime: "OntologyRuntime",
    actor: Actor,
    case_id: str,
) -> dict[str, Any]:
    """Read a single authorized EpisodeCase by case_id (public strictly blocked, anti-oracle NotFound)."""
    if actor.role == "__public__":
        raise PermissionDeniedError(
            "安全红线禁止公开访客查阅企业内部情景判例",
            code="PUBLIC_EPISODE_CASE_FORBIDDEN",
        )
    enforce_runtime_caller_access(runtime, actor)
    cid = str(case_id or "").strip()
    if not cid:
        raise GovernanceViolationError("请提供情景判例编号 case_id", code="INVALID_PARAMS")

    with runtime._session_factory() as session:
        case = session.get(EpisodeCase, cid)

    if case is None or not memory_entity_visible_to_actor(runtime, actor, case):
        raise NotFoundError(f"未找到可查阅的情景判例 {cid!r}", code="EPISODE_CASE_NOT_FOUND")
    return {"ok": True, "case": _case_summary_dict(case)}


def build_handbook_memory_section(
    runtime: "OntologyRuntime",
    actor: Actor,
) -> dict[str, Any]:
    """Build progressive-disclosure budgeted institutional memory payload for ``get_role_handbook`` (M6)."""
    budget: MemoryBudgetPolicy = getattr(runtime, "_memory_budget", MemoryBudgetPolicy())
    now = runtime.clock.now
    perms = memory_permissions_for_actor(runtime, actor)

    with runtime._session_factory() as session:
        all_docs = list(session.scalars(select(KnowledgeDoc)).all())
        all_cases = [] if actor.role == "__public__" else list(session.scalars(select(EpisodeCase)).all())

    visible_pub_docs = [
        d
        for d in all_docs
        if d.status == "PUBLISHED" and memory_entity_visible_to_actor(runtime, actor, d)
    ]
    visible_pub_docs.sort(key=lambda d: (0 if d.mandatory_on_dock else 1, d.slug, d.doc_id))

    mandatory_docs: list[dict[str, Any]] = []
    available_docs_index: list[dict[str, Any]] = []
    used_chars = 0
    stale_count = 0

    for d in visible_pub_docs:
        stale = _is_stale(d.review_by_at, now)
        if stale:
            stale_count += 1
        if d.mandatory_on_dock and len(mandatory_docs) < budget.max_mandatory_docs and used_chars < budget.max_mandatory_total_chars:
            remaining = budget.max_mandatory_total_chars - used_chars
            cap = min(budget.max_mandatory_chars_per_doc, remaining)
            raw_body = str(d.content_md or "").strip()
            raw_summary = str(d.summary or "").strip()
            excerpt_src = raw_body or raw_summary
            excerpt = excerpt_src[:cap]
            truncated = len(excerpt_src) > len(excerpt)
            used_chars += len(excerpt) + len(raw_summary[:200])
            mandatory_docs.append(
                {
                    "doc_id": d.doc_id,
                    "slug": d.slug,
                    "version": int(d.version or 1),
                    "title": d.title,
                    "doc_kind": d.doc_kind,
                    "governance_tier": d.governance_tier,
                    "summary": raw_summary,
                    "content_excerpt": excerpt,
                    "truncated": truncated,
                    "stale_warning": stale,
                }
            )
        if len(available_docs_index) < budget.max_index_entries:
            available_docs_index.append(
                {
                    "doc_id": d.doc_id,
                    "slug": d.slug,
                    "version": int(d.version or 1),
                    "title": d.title,
                    "doc_kind": d.doc_kind,
                    "governance_tier": d.governance_tier,
                    "summary": str(d.summary or "")[:200],
                    "mandatory_on_dock": bool(d.mandatory_on_dock),
                    "stale_warning": stale,
                }
            )

    caution_cases: list[dict[str, Any]] = []
    if actor.role != "__public__":
        pub_cases = [
            c
            for c in all_cases
            if c.status == "PUBLISHED" and memory_entity_visible_to_actor(runtime, actor, c)
        ]
        # Prioritize ANTI_PATTERN warnings on dock
        anti = [c for c in pub_cases if c.outcome_kind == "ANTI_PATTERN"]
        anti.sort(key=lambda c: (c.created_at or datetime.min.replace(tzinfo=timezone.utc)), reverse=True)
        for c in anti[: budget.max_caution_cases]:
            caution_cases.append(
                {
                    "case_id": c.case_id,
                    "title": c.title,
                    "outcome_kind": c.outcome_kind,
                    "anchor_entity": c.anchor_entity,
                    "lesson_learned": str(c.lesson_learned or "")[:300],
                    "tags": list(c.tags or ()),
                }
            )

    return {
        "mandatory_docs": mandatory_docs,
        "available_docs_index": available_docs_index,
        "caution_cases": caution_cases,
        "stale_doc_count": stale_count,
        "budget": {
            "max_mandatory_docs": budget.max_mandatory_docs,
            "max_mandatory_total_chars": budget.max_mandatory_total_chars,
            "used_chars": used_chars,
        },
        "permissions": perms,
    }
