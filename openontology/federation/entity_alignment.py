"""Lazy 4-Primitive Bilateral Entity Alignment & Interactive Grounding Sub-Protocol.

Implements Section 4 of ``docs/principles/integration_principles.md`` with zero external dependencies:
* Tier 1 (0 rounds): Authoritative public IDs (USCC, GTIN/GS1, IBAN) or persisted local
  PSM ``CrosswalkTable`` hit -> instant deterministic ``CONFIRM``.
* Tier 2 (1..N rounds): Boundary receptionist retrieves top-K local master-data candidates
  via L2-normalized vector distance (monotonically equivalent to cosine distance), applies
  hard negative discriminating-attribute & numeric-spec guards (preventing false merges like
  ``M8x20`` vs ``M8x25`` or ``0.25g`` vs ``0.5g``), and emits ``CLARIFY`` with desensitized
  candidate diffs whenever ambiguity remains.
* Tier 3 (Two-Way Echo-Check & Crosswalk Cache): Both sides verify the desensitized summary
  and unit compatibility before locking local PKs and writing ``(peer_org, bilateral_ref)``
  into each organization's private PSM ``CrosswalkTable``. Subsequent calls hit in 0 rounds.
* Hard Circuit Breaker: Exceeding ``max_rounds``, unit incompatibility, or missing match
  terminates deterministically in ``UNRESOLVED`` (never silent guessing or polite hallucination).
"""

from __future__ import annotations

import hashlib
import math
import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

from ..protocols import (
    AlignmentCandidateDiff,
    AlignmentMessage,
)
from ..runtime.adapters import AdapterStateStore, CrosswalkTable
from ..stereotypes import AlignmentStrategy, MasterArchetype, master_alignment_strategy


EmbedderFn = Callable[[str], Sequence[float]]

_FORBIDDEN_ATTR_KEYS = frozenset(
    {
        "internal_cost",
        "cost_price",
        "raw_db_id",
        "db_pk",
        "internal_uuid",
        "secret",
        "password",
        "api_key",
        "local_pk",
    }
)

_SPEC_NUMBER_RE = re.compile(
    r"(?<![a-z0-9])(?:m\d+(?:[x×*]\d+(?:\.\d+)?)?|\d+(?:\.\d+)?\s*(?:mg|g|kg|ml|l|mm|cm|m|gb|tb|g\+?\d+g?|\+\d+))(?![a-z0-9])",
    re.I,
)


def l2_normalize(vec: Sequence[float]) -> tuple[float, ...]:
    """Normalize a vector onto the unit L2 sphere so Euclidean and cosine distances align."""
    floats = [float(x) for x in vec]
    norm = math.sqrt(sum(x * x for x in floats))
    if norm <= 1e-12:
        return tuple(0.0 for _ in floats)
    return tuple(x / norm for x in floats)


def normalized_l2_distance(a: Sequence[float], b: Sequence[float]) -> float:
    """Compute Euclidean distance on L2-normalized vectors (``sqrt(2 * (1 - cos(u, v)))``)."""
    ua = l2_normalize(a)
    ub = l2_normalize(b)
    if len(ua) != len(ub):
        raise ValueError(f"Embedding dimension mismatch: {len(ua)} != {len(ub)}")
    if not any(ua) or not any(ub):
        return math.sqrt(2.0)
    sq = sum((x - y) ** 2 for x, y in zip(ua, ub))
    return math.sqrt(max(0.0, sq))


def default_char_ngram_embedder(text: str, *, dims: int = 128) -> tuple[float, ...]:
    """Zero-dependency deterministic CJK/Latin char n-gram + token embedder (L2-normalized)."""
    cleaned = re.sub(r"\s+", " ", (text or "").strip().lower())
    if not cleaned:
        return tuple(0.0 for _ in range(dims))
    bins = [0.0] * dims
    tokens = re.findall(r"[a-z0-9.+×*_-]+|[\u4e00-\u9fff]+", cleaned)
    features: list[str] = []
    for tok in tokens:
        features.append(f"t:{tok}")
        if len(tok) >= 2:
            for n in (2, 3):
                if len(tok) >= n:
                    for i in range(len(tok) - n + 1):
                        features.append(f"g{n}:{tok[i : i + n]}")
    compact = re.sub(r"\s+", "", cleaned)
    for i in range(max(0, len(compact) - 1)):
        features.append(f"bg:{compact[i : i + 2]}")

    for feat in features:
        digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
        idx = int.from_bytes(digest[:4], "big") % dims
        sign = 1.0 if (digest[4] & 1) == 0 else -1.0
        bins[idx] += sign
    return l2_normalize(bins)


def _extract_spec_tokens(text: str) -> set[str]:
    norm = (text or "").lower().replace("×", "x").replace("*", "x")
    out: set[str] = set()
    for m in _SPEC_NUMBER_RE.finditer(norm):
        out.add(re.sub(r"\s+", "", m.group(0)))
    return out


def _normalize_value(val: str) -> str:
    return re.sub(r"\s+", "", (val or "").strip().lower()).replace("×", "x").replace("*", "x")


def _has_sensitive_key(mapping: Mapping[str, Any]) -> str | None:
    for k in mapping:
        ks = str(k)
        klow = ks.lower()
        if ks.startswith("_") or klow.startswith("internal_") or klow in _FORBIDDEN_ATTR_KEYS:
            return ks
    return None


@dataclass(frozen=True)
class LocalMasterRecord:
    """One organization's private master-data catalog entry exposed strictly via desensitized projection."""

    local_pk: str
    entity_kind: str
    display_name: str
    external_ids: dict[str, str] = field(default_factory=dict)
    public_attributes: dict[str, str] = field(default_factory=dict)
    discriminating_keys: tuple[str, ...] = ()
    unit: str = ""
    masked_keys: tuple[str, ...] = ()
    archetype: MasterArchetype | None = None

    @property
    def alignment_strategy(self) -> AlignmentStrategy | None:
        return master_alignment_strategy(self.archetype)

    def safe_public_attributes(self) -> dict[str, str]:
        masked_set = {k.lower() for k in self.masked_keys} | set(_FORBIDDEN_ATTR_KEYS)
        out: dict[str, str] = {}
        for k, v in self.public_attributes.items():
            ks = str(k)
            klow = ks.lower()
            if ks.startswith("_") or klow.startswith("internal_") or klow in masked_set:
                continue
            out[ks] = str(v)
        return out

    def searchable_text(self) -> str:
        attrs = self.safe_public_attributes()
        parts = [self.display_name, self.unit, *attrs.values()]
        return " ".join(p for p in parts if p)

    def public_summary(self) -> dict[str, str]:
        summary = {"display_name": self.display_name, "entity_kind": self.entity_kind}
        if self.archetype:
            summary["archetype"] = self.archetype
        if self.unit:
            summary["unit"] = self.unit
        summary.update(self.safe_public_attributes())
        for scheme, code in sorted(self.external_ids.items()):
            summary[f"ext:{scheme}"] = str(code)
        return summary


@dataclass(frozen=True)
class CandidateHit:
    record: LocalMasterRecord
    l2_distance: float


class EntityAlignmentResponder:
    """Boundary receptionist / grounding responder for one autonomous organization.

    * Never leaks ``local_pk``, ``masked_keys``, or internal costs across the boundary.
    * Uses L2-normalized vector similarity ONLY for top-K candidate recall.
    * Enforces hard negative discriminating-attribute & numeric-spec checks before confirming.
    * Persists confirmed bilateral mappings into the organization's private PSM ``CrosswalkTable``.
    """

    def __init__(
        self,
        *,
        org_id: str,
        records: Sequence[LocalMasterRecord] = (),
        embedder: EmbedderFn | None = None,
        state_store: AdapterStateStore | None = None,
        service_name: str = "",
        max_rounds: int = 4,
        top_k: int = 5,
        max_l2_distance: float = 1.25,
        strong_match_l2_threshold: float = 0.45,
    ) -> None:
        self.org_id = org_id
        self._embedder: EmbedderFn = embedder or default_char_ngram_embedder
        self._max_rounds = max(1, int(max_rounds))
        self._top_k = max(1, int(top_k))
        self._max_l2_distance = float(max_l2_distance)
        self._strong_match_l2_threshold = float(strong_match_l2_threshold)
        self._state_store = state_store
        self._service_name = service_name or f"entity_alignment:{org_id}"

        self._peer_crosswalks: dict[str, CrosswalkTable] = {}
        self._records: dict[str, LocalMasterRecord] = {}
        self._vectors: dict[str, tuple[float, ...]] = {}
        self._pending_bindings: dict[str, tuple[str, str]] = {}  # (session_id) -> (bilateral_ref, local_pk)
        for rec in records:
            self.add_record(rec)

    def add_record(self, rec: LocalMasterRecord) -> None:
        self._records[rec.local_pk] = rec
        self._vectors[rec.local_pk] = l2_normalize(self._embedder(rec.searchable_text()))

    def _peer_service_name(self, peer_org: str) -> str:
        return f"{self._service_name}::{peer_org}"

    def _peer_crosswalk(self, peer_org: str) -> CrosswalkTable:
        cw = self._peer_crosswalks.get(peer_org)
        if cw is not None:
            return cw
        svc_name = self._peer_service_name(peer_org)
        cw = CrosswalkTable(
            on_bind=(
                (lambda ext, onto, s=svc_name: self._state_store.save_crosswalk_binding(s, ext, onto))
                if self._state_store is not None
                else None
            )
        )
        if self._state_store is not None:
            cw.hydrate(self._state_store.load_crosswalk(svc_name))
        self._peer_crosswalks[peer_org] = cw
        return cw

    def resolve_cached_pk(self, peer_org: str, bilateral_ref: str) -> str | None:
        return self._peer_crosswalk(peer_org).to_ontology_id(bilateral_ref, create_if_missing=False)

    def resolve_cached_bilateral_ref(self, peer_org: str, local_pk: str) -> str | None:
        try:
            return self._peer_crosswalk(peer_org).to_external_id(str(local_pk))
        except KeyError:
            return None

    def bind_crosswalk(self, peer_org: str, bilateral_ref: str, local_pk: str) -> None:
        if local_pk not in self._records:
            raise KeyError(f"Unknown local_pk {local_pk!r} in organization {self.org_id!r}")
        self._peer_crosswalk(peer_org).bind(bilateral_ref, local_pk)

    def _match_authoritative_id(
        self, entity_kind: str, external_ids: Mapping[str, str]
    ) -> LocalMasterRecord | None:
        if not external_ids:
            return None
        for rec in self._records.values():
            if rec.entity_kind != entity_kind:
                continue
            for scheme, code in external_ids.items():
                if not code:
                    continue
                if rec.external_ids.get(scheme) and rec.external_ids[scheme].strip() == str(code).strip():
                    return rec
        return None

    def _compatible_with_hard_guards(
        self,
        rec: LocalMasterRecord,
        *,
        natural_description: str,
        attributes: Mapping[str, str],
    ) -> bool:
        pub = rec.safe_public_attributes()
        # 1. Explicit attribute mismatch on any shared key eliminates candidate
        for k, v in attributes.items():
            if not str(v).strip():
                continue
            if k in pub and pub[k].strip():
                if _normalize_value(pub[k]) != _normalize_value(str(v)):
                    return False
        # 2. Numeric/spec tokens present in query (e.g. "M8x20", "0.25g") MUST match if candidate also has spec tokens
        q_specs = _extract_spec_tokens(natural_description + " " + " ".join(str(v) for v in attributes.values()))
        r_specs = _extract_spec_tokens(rec.searchable_text())
        if q_specs and r_specs and not q_specs.issubset(r_specs):
            return False
        # 3. For organization legal-name style entities, exact distinctive legal name token guard
        if rec.entity_kind == "organization" and natural_description.strip():
            q_norm = _normalize_value(natural_description)
            r_norm = _normalize_value(rec.display_name)
            # If both look like full company names (ending with 公司/集团/有限/inc/ltd/corp) and differ -> hard reject!
            legal_suffixes = ("有限公司", "股份公司", "有限责任公司", "集团", "公司", "ltd", "inc", "corp")
            if any(q_norm.endswith(s) for s in legal_suffixes) and any(r_norm.endswith(s) for s in legal_suffixes):
                if q_norm != r_norm:
                    return False
        return True

    def retrieve_candidates(
        self,
        *,
        entity_kind: str,
        natural_description: str,
        attributes: Mapping[str, str] = (),
        unit: str = "",
    ) -> tuple[list[CandidateHit], bool]:
        """Return ``(candidates, unit_mismatch_detected)`` using normalized L2 vector distance + hard guards."""
        attr_map = dict(attributes)
        query_text = " ".join(p for p in (natural_description, unit, *attr_map.values()) if p)
        q_vec = l2_normalize(self._embedder(query_text))

        guard_matched: list[CandidateHit] = []
        for rec in self._records.values():
            if rec.entity_kind != entity_kind:
                continue
            if not self._compatible_with_hard_guards(
                rec, natural_description=natural_description, attributes=attr_map
            ):
                continue
            dist = normalized_l2_distance(q_vec, self._vectors[rec.local_pk])
            if dist <= self._max_l2_distance:
                guard_matched.append(CandidateHit(record=rec, l2_distance=dist))

        if not guard_matched:
            return [], False

        guard_matched.sort(key=lambda h: (h.l2_distance, h.record.display_name))
        if unit.strip():
            unit_norm = _normalize_value(unit)
            unit_ok = [
                h
                for h in guard_matched
                if not h.record.unit.strip() or _normalize_value(h.record.unit) == unit_norm
            ]
            if not unit_ok:
                return [], True
            guard_matched = unit_ok

        return guard_matched[: self._top_k], False

    def _build_candidate_diffs(self, hits: Sequence[CandidateHit]) -> list[AlignmentCandidateDiff]:
        all_keys: set[str] = set()
        for h in hits:
            all_keys.update(h.record.discriminating_keys)
            all_keys.update(h.record.safe_public_attributes().keys())

        varying_keys: list[str] = []
        for k in sorted(all_keys):
            vals = {h.record.safe_public_attributes().get(k, "") for h in hits}
            if len(vals) > 1 or any(k in h.record.discriminating_keys for h in hits):
                varying_keys.append(k)

        diffs: list[AlignmentCandidateDiff] = []
        for idx, h in enumerate(hits, start=1):
            pub = h.record.safe_public_attributes()
            distinguishing = {k: pub[k] for k in varying_keys if k in pub}
            diffs.append(
                AlignmentCandidateDiff(
                    candidate_tag=f"OPT-{idx}",
                    display_name=h.record.display_name,
                    distinguishing_attributes=distinguishing,
                    unit=h.record.unit,
                )
            )
        return diffs

    def _make_bilateral_ref(self, rec: LocalMasterRecord, peer_org: str) -> str:
        # Prefer authoritative external ID when present; otherwise deterministic opaque commercial ref (NEVER local_pk!)
        for scheme in ("uscc", "gtin", "ean", "iban"):
            if rec.external_ids.get(scheme):
                return f"{scheme}:{rec.external_ids[scheme]}"
        digest = hashlib.sha256(f"{self.org_id}|{peer_org}|{rec.entity_kind}|{rec.local_pk}".encode("utf-8")).hexdigest()[:12]
        return f"bref:{self.org_id}:{rec.entity_kind}:{digest}"

    def _unresolved(self, msg: AlignmentMessage, reason: str, text: str) -> AlignmentMessage:
        return AlignmentMessage(
            session_id=msg.session_id,
            round_no=msg.round_no,
            action="UNRESOLVED",
            sender_org=self.org_id,
            target_org=msg.sender_org,
            entity_kind=msg.entity_kind,
            unresolved_reason=reason,  # type: ignore[arg-type]
            message=text,
        )

    def handle_message(self, msg: AlignmentMessage) -> AlignmentMessage:
        """Process one inbound ``AlignmentMessage`` under the 4-primitive state machine."""
        leaked = _has_sensitive_key(msg.attributes) or _has_sensitive_key(msg.external_ids)
        if leaked:
            return self._unresolved(
                msg,
                "SENSITIVE_LEAK_BLOCKED",
                f"Blocked sensitive/internal key {leaked!r} in alignment message",
            )

        # Handle peer's Echo-Check CONFIRM to commit local Crosswalk
        if msg.action == "CONFIRM":
            pending = self._pending_bindings.get(msg.session_id)
            if pending is None:
                return self._unresolved(msg, "ECHO_MISMATCH", "No pending alignment session to confirm")
            bilateral_ref, local_pk = pending
            rec = self._records[local_pk]
            if msg.bilateral_ref and msg.bilateral_ref != bilateral_ref:
                return self._unresolved(msg, "ECHO_MISMATCH", "Bilateral reference mismatch during echo check")
            if msg.unit and rec.unit and _normalize_value(msg.unit) != _normalize_value(rec.unit):
                return self._unresolved(msg, "UNIT_MISMATCH", f"Unit mismatch on echo check: {msg.unit!r} vs {rec.unit!r}")
            self.bind_crosswalk(msg.sender_org, bilateral_ref, local_pk)
            self._pending_bindings.pop(msg.session_id, None)
            return AlignmentMessage(
                session_id=msg.session_id,
                round_no=msg.round_no,
                action="CONFIRM",
                sender_org=self.org_id,
                target_org=msg.sender_org,
                entity_kind=rec.entity_kind,
                unit=rec.unit,
                confirmed_summary=rec.public_summary(),
                bilateral_ref=bilateral_ref,
                message="双边实体对齐确认完成并已写入本端映射表",
            )

        # Tier 1A: 0-round Crosswalk cache hit
        if msg.bilateral_ref:
            cached_pk = self.resolve_cached_pk(msg.sender_org, msg.bilateral_ref)
            if cached_pk is not None and cached_pk in self._records:
                rec = self._records[cached_pk]
                if msg.unit and rec.unit and _normalize_value(msg.unit) != _normalize_value(rec.unit):
                    return self._unresolved(msg, "UNIT_MISMATCH", f"Unit mismatch against cached crosswalk: {msg.unit!r} vs {rec.unit!r}")
                return AlignmentMessage(
                    session_id=msg.session_id,
                    round_no=0,
                    action="CONFIRM",
                    sender_org=self.org_id,
                    target_org=msg.sender_org,
                    entity_kind=rec.entity_kind,
                    unit=rec.unit,
                    confirmed_summary=rec.public_summary(),
                    bilateral_ref=msg.bilateral_ref,
                    message="命中本地 Crosswalk 映射（0 轮直通）",
                )

        # Tier 1B: 0-round Authoritative Public ID exact match
        auth_hit = self._match_authoritative_id(msg.entity_kind, msg.external_ids)
        if auth_hit is not None:
            if msg.unit and auth_hit.unit and _normalize_value(msg.unit) != _normalize_value(auth_hit.unit):
                return self._unresolved(
                    msg,
                    "UNIT_MISMATCH",
                    f"Authoritative ID matched {auth_hit.display_name}, but unit mismatched ({msg.unit!r} vs {auth_hit.unit!r})",
                )
            bref = self._make_bilateral_ref(auth_hit, msg.sender_org)
            self.bind_crosswalk(msg.sender_org, bref, auth_hit.local_pk)
            return AlignmentMessage(
                session_id=msg.session_id,
                round_no=0,
                action="CONFIRM",
                sender_org=self.org_id,
                target_org=msg.sender_org,
                entity_kind=auth_hit.entity_kind,
                external_ids=dict(auth_hit.external_ids),
                unit=auth_hit.unit,
                confirmed_summary=auth_hit.public_summary(),
                bilateral_ref=bref,
                message="命中权威公共编码精确匹配（0 轮直通）",
            )

        # Tier 2 & 3: Vector candidate recall + hard guards
        hits, unit_mismatch = self.retrieve_candidates(
            entity_kind=msg.entity_kind,
            natural_description=msg.natural_description,
            attributes=msg.attributes,
            unit=msg.unit,
        )
        if unit_mismatch:
            return self._unresolved(
                msg,
                "UNIT_MISMATCH",
                f"候选主数据存在但计量单位与请求 {msg.unit!r} 不兼容，拒绝错位坍缩",
            )
        if not hits:
            return self._unresolved(
                msg,
                "NO_MATCH",
                f"未找到与 {msg.natural_description!r} 匹配且通过排异核对的主数据",
            )

        # Determine if unique unambiguous match is established
        top = hits[0]
        rec = top.record
        pub = rec.safe_public_attributes()
        missing_discriminators = [
            k
            for k in rec.discriminating_keys
            if k in pub
            and pub[k].strip()
            and k not in msg.attributes
            and _normalize_value(pub[k]) not in _normalize_value(msg.natural_description)
        ]

        explicit_discriminators_matched = bool(rec.discriminating_keys) and all(
            k in msg.attributes and _normalize_value(msg.attributes[k]) == _normalize_value(pub.get(k, ""))
            for k in rec.discriminating_keys
            if pub.get(k, "").strip()
        )
        is_ambiguous = len(hits) > 1 or bool(missing_discriminators) or top.l2_distance > self._strong_match_l2_threshold
        # If multiple candidates exist, even a low distance on hits[0] MUST NOT auto-merge!
        if len(hits) == 1 and not missing_discriminators:
            if top.l2_distance <= self._strong_match_l2_threshold or msg.round_no >= 2:
                is_ambiguous = False
            elif explicit_discriminators_matched and top.l2_distance <= 0.90:
                is_ambiguous = False

        if is_ambiguous:
            if msg.round_no >= self._max_rounds:
                return self._unresolved(
                    msg,
                    "AMBIGUOUS_LIMIT_EXCEEDED",
                    f"已达最大澄清轮次上限（{self._max_rounds} 轮）仍未消除歧义，硬熔断转人工处理",
                )
            diffs = self._build_candidate_diffs(hits)
            diff_keys = sorted({k for d in diffs for k in d.distinguishing_attributes})
            question = (
                f"检索到 {len(diffs)} 个候选主数据，请明确以下区分属性以完成唯一坍缩：{', '.join(diff_keys) or '具体型号/规格'}"
            )
            return AlignmentMessage(
                session_id=msg.session_id,
                round_no=msg.round_no,
                action="CLARIFY",
                sender_org=self.org_id,
                target_org=msg.sender_org,
                entity_kind=msg.entity_kind,
                clarification_question=question,
                candidate_diffs=diffs,
                message=question,
            )

        # Unique candidate collapsed -> emit CONFIRM proposal for two-way Echo-Check
        bref = self._make_bilateral_ref(rec, msg.sender_org)
        self._pending_bindings[msg.session_id] = (bref, rec.local_pk)
        return AlignmentMessage(
            session_id=msg.session_id,
            round_no=msg.round_no,
            action="CONFIRM",
            sender_org=self.org_id,
            target_org=msg.sender_org,
            entity_kind=rec.entity_kind,
            external_ids=dict(rec.external_ids),
            unit=rec.unit,
            confirmed_summary=rec.public_summary(),
            bilateral_ref=bref,
            message=f"已唯一坍缩至「{rec.display_name}」，请核对脱敏规格摘要后双向确认",
        )


@dataclass(frozen=True)
class BilateralAlignmentResult:
    """Outcome of a bounded bilateral entity alignment session."""

    session_id: str
    status: str  # "CONFIRMED" | "UNRESOLVED"
    rounds_used: int
    bilateral_ref: str = ""
    initiator_local_pk: str = ""
    responder_local_pk: str = ""
    confirmed_summary: dict[str, str] = field(default_factory=dict)
    unresolved_reason: str = ""
    transcript: tuple[AlignmentMessage, ...] = ()


ClarifierFn = Callable[[AlignmentMessage, LocalMasterRecord | None], dict[str, str] | None]


def run_bilateral_alignment(
    *,
    initiator: EntityAlignmentResponder,
    responder: EntityAlignmentResponder,
    initiator_local_pk: str = "",
    entity_kind: str,
    natural_description: str = "",
    external_ids: Mapping[str, str] | None = None,
    attributes: Mapping[str, str] | None = None,
    unit: str = "",
    bilateral_ref: str = "",
    clarifier: ClarifierFn | None = None,
    max_rounds: int = 4,
) -> BilateralAlignmentResult:
    """Execute a bounded lazy bilateral entity alignment session with two-way Echo-Check.

    * On repeat calls where ``bilateral_ref`` is already cached in both sides' PSM Crosswalks
      (or authoritative ``external_ids`` match), resolves in **0 rounds**.
    * On ambiguous queries, loops ``PROPOSE -> CLARIFY`` up to ``max_rounds``, calling
      ``clarifier(clarify_msg, initiator_record)`` to supply additional non-sensitive traits.
    * Before committing to either side's Crosswalk, performs a **Two-Way Echo-Check** verifying
      unit and distinguishing attribute agreement.
    """
    session_id = f"align_{uuid.uuid4().hex[:10]}"
    init_rec = initiator._records.get(initiator_local_pk) if initiator_local_pk else None

    eff_desc = natural_description or (init_rec.display_name if init_rec else "")
    eff_ext = dict(external_ids or (init_rec.external_ids if init_rec else {}))
    eff_attrs = dict(attributes or {})
    eff_unit = unit or (init_rec.unit if init_rec else "")

    # 0-round local Crosswalk short-circuit if initiator already mapped this local_pk to responder
    eff_bref = bilateral_ref
    if not eff_bref and initiator_local_pk:
        cached_ref = initiator.resolve_cached_bilateral_ref(responder.org_id, initiator_local_pk)
        if cached_ref:
            eff_bref = cached_ref

    transcript: list[AlignmentMessage] = []
    cur_round = 1

    while cur_round <= max_rounds:
        propose = AlignmentMessage(
            session_id=session_id,
            round_no=cur_round,
            action="PROPOSE",
            sender_org=initiator.org_id,
            target_org=responder.org_id,
            entity_kind=entity_kind,
            external_ids=eff_ext,
            natural_description=eff_desc,
            attributes=eff_attrs,
            unit=eff_unit,
            bilateral_ref=eff_bref,
        )
        transcript.append(propose)
        reply = responder.handle_message(propose)
        transcript.append(reply)

        if reply.action == "UNRESOLVED":
            return BilateralAlignmentResult(
                session_id=session_id,
                status="UNRESOLVED",
                rounds_used=reply.round_no,
                unresolved_reason=reply.unresolved_reason,
                transcript=tuple(transcript),
            )

        if reply.action == "CONFIRM":
            # Initiator-side Echo-Check before committing bilateral Crosswalk
            if eff_unit and reply.unit and _normalize_value(eff_unit) != _normalize_value(reply.unit):
                return BilateralAlignmentResult(
                    session_id=session_id,
                    status="UNRESOLVED",
                    rounds_used=reply.round_no,
                    unresolved_reason="UNIT_MISMATCH",
                    transcript=tuple(transcript),
                )
            if init_rec is not None:
                init_pub = init_rec.safe_public_attributes()
                for k in init_rec.discriminating_keys:
                    if k in init_pub and k in reply.confirmed_summary:
                        if _normalize_value(init_pub[k]) != _normalize_value(reply.confirmed_summary[k]):
                            return BilateralAlignmentResult(
                                session_id=session_id,
                                status="UNRESOLVED",
                                rounds_used=reply.round_no,
                                unresolved_reason="ECHO_MISMATCH",
                                transcript=tuple(transcript),
                            )

            # Send initiator's Echo-Check CONFIRM back to responder if pending
            if session_id in responder._pending_bindings:
                echo_confirm = AlignmentMessage(
                    session_id=session_id,
                    round_no=reply.round_no,
                    action="CONFIRM",
                    sender_org=initiator.org_id,
                    target_org=responder.org_id,
                    entity_kind=entity_kind,
                    unit=reply.unit or eff_unit,
                    confirmed_summary=init_rec.public_summary() if init_rec else dict(reply.confirmed_summary),
                    bilateral_ref=reply.bilateral_ref,
                    message="发起方复核脱敏规格一致，双向确认",
                )
                transcript.append(echo_confirm)
                ack = responder.handle_message(echo_confirm)
                transcript.append(ack)
                if ack.action != "CONFIRM":
                    return BilateralAlignmentResult(
                        session_id=session_id,
                        status="UNRESOLVED",
                        rounds_used=ack.round_no,
                        unresolved_reason=ack.unresolved_reason or "ECHO_MISMATCH",
                        transcript=tuple(transcript),
                    )
                reply = ack

            # Commit initiator's own local Crosswalk (if initiator has a local_pk)
            if initiator_local_pk and initiator_local_pk in initiator._records:
                initiator.bind_crosswalk(responder.org_id, reply.bilateral_ref, initiator_local_pk)

            resp_pk = responder.resolve_cached_pk(initiator.org_id, reply.bilateral_ref) or ""
            return BilateralAlignmentResult(
                session_id=session_id,
                status="CONFIRMED",
                rounds_used=reply.round_no,
                bilateral_ref=reply.bilateral_ref,
                initiator_local_pk=initiator_local_pk,
                responder_local_pk=resp_pk,
                confirmed_summary=dict(reply.confirmed_summary),
                transcript=tuple(transcript),
            )

        # reply.action == "CLARIFY"
        if clarifier is None:
            return BilateralAlignmentResult(
                session_id=session_id,
                status="UNRESOLVED",
                rounds_used=cur_round,
                unresolved_reason="AMBIGUOUS_LIMIT_EXCEEDED",
                transcript=tuple(transcript),
            )
        extra = clarifier(reply, init_rec)
        if not extra:
            return BilateralAlignmentResult(
                session_id=session_id,
                status="UNRESOLVED",
                rounds_used=cur_round,
                unresolved_reason="AMBIGUOUS_LIMIT_EXCEEDED",
                transcript=tuple(transcript),
            )
        for k, v in extra.items():
            if k == "unit":
                eff_unit = str(v)
            elif k == "natural_description":
                eff_desc = str(v)
            else:
                eff_attrs[str(k)] = str(v)
        cur_round += 1

    return BilateralAlignmentResult(
        session_id=session_id,
        status="UNRESOLVED",
        rounds_used=max_rounds,
        unresolved_reason="AMBIGUOUS_LIMIT_EXCEEDED",
        transcript=tuple(transcript),
    )


__all__ = [
    "EmbedderFn",
    "l2_normalize",
    "normalized_l2_distance",
    "default_char_ngram_embedder",
    "LocalMasterRecord",
    "CandidateHit",
    "EntityAlignmentResponder",
    "BilateralAlignmentResult",
    "ClarifierFn",
    "run_bilateral_alignment",
]
