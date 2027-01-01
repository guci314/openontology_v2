"""OpenOntology v4 Built-in Enterprise Dual-Memory Primitives (Pure PIM, RFC-0014).

Zero database, SQLAlchemy, network, or runtime imports (strict Gate 1 PIM purity).
Defines the two orthogonal connectionist institutional memory entities mounted on every
``Ontology`` alongside ``WorkItem`` / ``WorkItemGroup``:

* ``KnowledgeDoc(Entity)`` -- Versioned living semantic & procedural enterprise memory
  (policies, SOP manuals, playbooks, references, public FAQs) with atomic single-active-
  ``PUBLISHED``-per-slug lifecycle (``DRAFT -> PUBLISHED -> SUPERSEDED``).
* ``EpisodeCase(Entity)`` -- Curated warm-tier episodic precedents & incident post-mortems
  (``PRECEDENT`` / ``ANTI_PATTERN`` / ``OBSERVATION``) anchored to structured entities with
  strict RBAC/RLS isolation and zero public exposure.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Annotated, Any

from .dsl import Actor, AttachmentRef, Entity, TxContext, action, field
from .errors import InvariantError

VALID_DOC_KINDS: frozenset[str] = frozenset({"policy", "sop", "playbook", "reference", "faq"})
VALID_GOVERNANCE_TIERS: frozenset[str] = frozenset({"L1_OPERATIONAL", "L2_CONSTITUTIONAL"})
VALID_OUTCOME_KINDS: frozenset[str] = frozenset({"PRECEDENT", "ANTI_PATTERN", "OBSERVATION"})

BUILTIN_MEMORY_ENTITIES: frozenset[str] = frozenset({"KnowledgeDoc", "EpisodeCase"})
BUILTIN_MEMORY_ACTIONS: frozenset[str] = frozenset(
    {
        "KnowledgeDoc.create_draft",
        "KnowledgeDoc.update_draft",
        "KnowledgeDoc.publish",
        "KnowledgeDoc.supersede",
        "EpisodeCase.create_draft",
        "EpisodeCase.publish",
        "EpisodeCase.archive",
    }
)


@dataclass(frozen=True)
class MemoryBudgetPolicy:
    """Progressive-disclosure character & item ceilings for role handbook memory injection (RFC-0014 M6)."""

    max_mandatory_docs: int = 6
    max_mandatory_chars_per_doc: int = 1200
    max_mandatory_total_chars: int = 4800
    max_index_entries: int = 40
    max_caution_cases: int = 3
    max_read_doc_chars: int = 24000


def _clean_str_list(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        return [s.strip() for s in raw.split(",") if s.strip()]
    if isinstance(raw, (list, tuple, set)):
        out: list[str] = []
        for item in raw:
            s = str(item or "").strip()
            if s and s not in out:
                out.append(s)
        return out
    return []


def _clean_str_dict(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    return {str(k).strip(): str(v).strip() for k, v in raw.items() if str(k).strip() and str(v).strip()}


def _clean_attachments(raw: Any) -> list[AttachmentRef]:
    if not raw or not isinstance(raw, (list, tuple)):
        return []
    out: list[AttachmentRef] = []
    for item in raw:
        if isinstance(item, AttachmentRef):
            out.append(item)
        elif isinstance(item, dict):
            out.append(AttachmentRef.model_validate(item))
    return out


def _enforce_actor_rls_on_write(actor: Actor | None, scope: dict[str, str]) -> dict[str, str]:
    """Ensure RLS-scoped non-admin actors cannot plant memory items outside their own RLS slice."""
    eff = dict(scope)
    if actor is None or actor.role == "admin" or not actor.rls_tags:
        return eff
    for k, v in actor.rls_tags.items():
        if k in eff and str(eff[k]) != str(v):
            raise InvariantError(
                f"受限数据范围岗位严禁跨区创建或篡改他区记忆（字段 {k!r} 冲突）",
                code="MEMORY_RLS_SCOPE_MISMATCH",
            )
        eff[k] = str(v)
    return eff


class KnowledgeDoc(Entity):
    """企业规范文档：内置版本化活态语义知识与岗位操作手册实体（RFC-0014）。"""

    __tablename__ = "ontology_knowledge_docs"
    __state_labels__ = {
        "DRAFT": "草稿编制中",
        "PUBLISHED": "已发布生效",
        "SUPERSEDED": "已废止替代",
    }
    __transitions__ = {
        "DRAFT": ("PUBLISHED", "SUPERSEDED"),
        "PUBLISHED": ("SUPERSEDED",),
        "SUPERSEDED": (),
    }

    doc_id: str = field(primary_key=True, auto_generate=True, id_prefix="DOC-", description="规范文档编号")
    slug: str = field(index=True, description="文档稳定逻辑标识")
    version: int = field(default=1, description="版本号")
    title: str = field(description="文档标题")
    doc_kind: str = field(default="policy", index=True, description="文档类型（policy/sop/playbook/reference/faq）")
    governance_tier: str = field(
        default="L1_OPERATIONAL",
        index=True,
        description="治理层级（L1_OPERATIONAL 操作级 / L2_CONSTITUTIONAL 宪法级）",
    )
    summary: str = field(default="", description="精炼摘要（上岗手册首屏投喂）")
    content_md: str = field(default="", description="Markdown 正文内容")
    attachments: list[AttachmentRef] = field(default_factory=list, description="关联附图或附件凭证")
    audience_roles: list[str] = field(default_factory=list, description="可见岗位清单（支持 * 或 __public__）")
    rls_scope: dict[str, str] = field(default_factory=dict, description="数据范围隔离标签")
    mandatory_on_dock: bool = field(default=False, description="上岗手册是否强制首屏摘要注入")
    linked_entities: list[str] = field(default_factory=list, description="关联业务对象名称（反腐烂追踪）")
    derived_from_case_ids: list[str] = field(default_factory=list, description="巩固来源判例编号清单")
    supersedes_doc_id: str = field(default="", description="替代的上一版本文档编号")
    owner_role: str = field(default="", description="维护责任岗位")
    review_by_at: datetime | None = field(default=None, description="下次反腐烂复核截止时间")
    status: str = field(default="DRAFT", index=True, description="文档发布状态")
    created_by: str = field(default="", description="起草人标识")
    published_by: str = field(default="", description="核准发布人标识")
    published_at: datetime | None = field(default=None, description="正式发布时间")
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc), description="创建时间")

    @action(roles=(), description="编辑规范文档草稿")
    def update_draft(
        self,
        *,
        title: Annotated[str | None, field(description="文档标题")] = None,
        summary: Annotated[str | None, field(description="精炼摘要")] = None,
        content_md: Annotated[str | None, field(description="Markdown 正文")] = None,
        doc_kind: Annotated[str | None, field(description="文档类型")] = None,
        governance_tier: Annotated[str | None, field(description="治理层级")] = None,
        audience_roles: Annotated[list[str] | str | None, field(description="可见岗位清单")] = None,
        rls_scope: Annotated[dict[str, str] | None, field(description="数据范围隔离标签")] = None,
        mandatory_on_dock: Annotated[bool | None, field(description="上岗手册是否强制注入")] = None,
        linked_entities: Annotated[list[str] | str | None, field(description="关联业务对象名称")] = None,
        derived_from_case_ids: Annotated[list[str] | str | None, field(description="来源判例编号")] = None,
        owner_role: Annotated[str | None, field(description="维护责任岗位")] = None,
        review_by_at: Annotated[datetime | None, field(description="下次复核截止时间")] = None,
        actor: Actor | None = None,
    ) -> None:
        if self.status != "DRAFT":
            raise InvariantError(
                f"规范文档 {self.doc_id} 当前状态 {self.status!r} 不可直接编辑，请新建修订草稿",
                code="DOC_NOT_DRAFT",
            )
        if title is not None:
            ct = str(title).strip()
            if not ct:
                raise InvariantError("规范文档标题不能为空", code="EMPTY_DOC_TITLE")
            self.title = ct
        if doc_kind is not None:
            ck = str(doc_kind).strip().lower()
            if ck not in VALID_DOC_KINDS:
                raise InvariantError(f"无效的文档类型 {doc_kind!r}", code="INVALID_DOC_KIND")
            self.doc_kind = ck
        if governance_tier is not None:
            gt = str(governance_tier).strip().upper()
            if gt not in VALID_GOVERNANCE_TIERS:
                raise InvariantError(f"无效的治理层级 {governance_tier!r}", code="INVALID_GOVERNANCE_TIER")
            self.governance_tier = gt
        if summary is not None:
            self.summary = str(summary).strip()
        if content_md is not None:
            self.content_md = str(content_md)
        if audience_roles is not None:
            self.audience_roles = _clean_str_list(audience_roles)
        if rls_scope is not None:
            self.rls_scope = _enforce_actor_rls_on_write(actor, _clean_str_dict(rls_scope))
        if mandatory_on_dock is not None:
            self.mandatory_on_dock = bool(mandatory_on_dock)
        if linked_entities is not None:
            self.linked_entities = _clean_str_list(linked_entities)
        if derived_from_case_ids is not None:
            self.derived_from_case_ids = _clean_str_list(derived_from_case_ids)
        if owner_role is not None:
            self.owner_role = str(owner_role).strip()
        if review_by_at is not None:
            self.review_by_at = review_by_at

    @action(roles=(), description="发布规范文档并原子替代旧生效版")
    def publish(self, tx: TxContext, *, actor: Actor | None = None) -> None:
        if self.status != "DRAFT":
            raise InvariantError(
                f"规范文档 {self.doc_id} 当前状态 {self.status!r} 不可发布",
                code="DOC_NOT_DRAFT",
            )
        if not str(self.slug or "").strip() or not str(self.title or "").strip():
            raise InvariantError("发布规范文档前必须填齐 slug 与标题", code="INCOMPLETE_DOC")
        if not str(self.summary or "").strip() and not str(self.content_md or "").strip():
            raise InvariantError("发布规范文档必须提供摘要或正文内容", code="EMPTY_DOC_CONTENT")
        if self.doc_kind not in VALID_DOC_KINDS:
            raise InvariantError(f"无效的文档类型 {self.doc_kind!r}", code="INVALID_DOC_KIND")
        if self.governance_tier not in VALID_GOVERNANCE_TIERS:
            raise InvariantError(f"无效的治理层级 {self.governance_tier!r}", code="INVALID_GOVERNANCE_TIER")
        if "__public__" in (self.audience_roles or ()) and (self.rls_scope or {}):
            raise InvariantError("对外公开文档（__public__）不得附带内部租户 rls_scope", code="PUBLIC_DOC_RLS_FORBIDDEN")

        existing_pub = [
            d
            for d in tx.query(KnowledgeDoc, slug=self.slug, status="PUBLISHED")
            if d.doc_id != self.doc_id
        ]
        max_ver = int(self.version or 1)
        for prev in existing_pub:
            prev.status = "SUPERSEDED"
            if not self.supersedes_doc_id:
                self.supersedes_doc_id = prev.doc_id
            if int(prev.version or 1) >= max_ver:
                max_ver = int(prev.version or 1) + 1
        self.version = max_ver
        self.status = "PUBLISHED"
        self.published_by = actor.actor_id if actor is not None else ""
        self.published_at = tx.now

    @action(roles=(), description="废止规范文档")
    def supersede(self, *, reason: Annotated[str, field(description="废止原因说明")] = "") -> None:
        if self.status not in ("DRAFT", "PUBLISHED"):
            raise InvariantError(f"规范文档 {self.doc_id} 已处于 {self.status!r} 状态", code="DOC_ALREADY_SUPERSEDED")
        self.status = "SUPERSEDED"


class EpisodeCase(Entity):
    """历史判例复盘：内置企业核准情景判例与事故复盘档案（RFC-0014 温层情景记忆）。"""

    __tablename__ = "ontology_episode_cases"
    __state_labels__ = {
        "DRAFT": "复盘草稿",
        "PUBLISHED": "已核准入库",
        "ARCHIVED": "已归档停用",
    }
    __transitions__ = {
        "DRAFT": ("PUBLISHED", "ARCHIVED"),
        "PUBLISHED": ("ARCHIVED",),
        "ARCHIVED": (),
    }

    case_id: str = field(primary_key=True, auto_generate=True, id_prefix="CASE-", description="情景判例编号")
    title: str = field(description="判例或事故复盘标题")
    outcome_kind: str = field(
        default="PRECEDENT",
        index=True,
        description="判例性质（PRECEDENT 正面判例 / ANTI_PATTERN 踩坑反例 / OBSERVATION 边缘观察）",
    )
    anchor_entity: str = field(default="", index=True, description="锚定结构化业务对象名")
    anchor_id: str = field(default="", index=True, description="锚定具体单据主键")
    source_kind: str = field(default="", description="原始轨迹类型（work_item/counter_thread/ledger/manual）")
    source_id: str = field(default="", description="原始轨迹编号")
    context_summary: str = field(description="当时面临的边界情境摘要")
    decision_rationale: str = field(default="", description="当时决策与裁决依据")
    lesson_learned: str = field(description="后续同类场景行动指引或避坑警示")
    tags: list[str] = field(default_factory=list, description="结构化检索标签")
    attachments: list[AttachmentRef] = field(default_factory=list, description="关键现场截图或凭证")
    audience_roles: list[str] = field(default_factory=list, description="可见岗位清单（严禁包含 __public__）")
    rls_scope: dict[str, str] = field(default_factory=dict, description="数据范围隔离标签")
    consolidated_doc_ids: list[str] = field(default_factory=list, description="已巩固吸收到的规范文档编号")
    status: str = field(default="DRAFT", index=True, description="判例审核状态")
    created_by: str = field(default="", description="提报人标识")
    approved_by: str = field(default="", description="核准入库人标识")
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc), description="创建时间")

    @action(roles=(), description="核准情景判例正式入库")
    def publish(self, tx: TxContext, *, actor: Actor | None = None) -> None:
        if self.status != "DRAFT":
            raise InvariantError(f"情景判例 {self.case_id} 当前状态 {self.status!r} 不可发布", code="CASE_NOT_DRAFT")
        if "__public__" in (self.audience_roles or ()):
            raise InvariantError(
                "安全红线禁止将情景判例暴露给公开访客（__public__）",
                code="PUBLIC_EPISODE_CASE_FORBIDDEN",
            )
        if not str(self.title or "").strip() or not str(self.context_summary or "").strip() or not str(self.lesson_learned or "").strip():
            raise InvariantError("核准入库的情景判例必须写明标题、情境摘要与复盘教训", code="INCOMPLETE_CASE")
        if self.outcome_kind not in VALID_OUTCOME_KINDS:
            raise InvariantError(f"无效的判例性质 {self.outcome_kind!r}", code="INVALID_OUTCOME_KIND")
        self.status = "PUBLISHED"
        self.approved_by = actor.actor_id if actor is not None else ""

    @action(roles=(), description="归档停用情景判例")
    def archive(self, *, reason: Annotated[str, field(description="归档原因说明")] = "") -> None:
        if self.status not in ("DRAFT", "PUBLISHED"):
            raise InvariantError(f"情景判例 {self.case_id} 已处于 {self.status!r} 状态", code="CASE_ALREADY_ARCHIVED")
        self.status = "ARCHIVED"


def create_knowledge_doc_draft(
    tx: TxContext,
    *,
    slug: Annotated[str, field(description="文档稳定逻辑标识")],
    title: Annotated[str, field(description="文档标题")],
    doc_kind: Annotated[str, field(description="文档类型（policy/sop/playbook/reference/faq）")] = "policy",
    governance_tier: Annotated[str, field(description="治理层级（L1_OPERATIONAL/L2_CONSTITUTIONAL）")] = "L1_OPERATIONAL",
    summary: Annotated[str, field(description="精炼摘要")] = "",
    content_md: Annotated[str, field(description="Markdown 正文内容")] = "",
    attachments: Annotated[list[dict[str, Any]] | None, field(description="关联附件凭证")] = None,
    audience_roles: Annotated[list[str] | str | None, field(description="可见岗位清单（逗号分隔或列表）")] = None,
    rls_scope: Annotated[dict[str, str] | None, field(description="数据范围隔离标签")] = None,
    mandatory_on_dock: Annotated[bool, field(description="上岗手册是否强制首屏摘要注入")] = False,
    linked_entities: Annotated[list[str] | str | None, field(description="关联业务对象名称")] = None,
    derived_from_case_ids: Annotated[list[str] | str | None, field(description="巩固来源判例编号")] = None,
    owner_role: Annotated[str, field(description="维护责任岗位")] = "",
    review_by_at: Annotated[datetime | None, field(description="下次反腐烂复核截止时间")] = None,
    doc_id: Annotated[str, field(description="文档编号（留空自动生成）")] = "",
    actor: Actor | None = None,
) -> str:
    """创建一份企业规范文档草稿（同 slug 自动递增版本号，初始状态为 DRAFT）。"""
    clean_slug = str(slug or "").strip()
    clean_title = str(title or "").strip()
    if not clean_slug:
        raise InvariantError("文档稳定逻辑标识 slug 不能为空", code="EMPTY_DOC_SLUG")
    if not clean_title:
        raise InvariantError("文档标题不能为空", code="EMPTY_DOC_TITLE")
    ck = str(doc_kind or "policy").strip().lower()
    if ck not in VALID_DOC_KINDS:
        raise InvariantError(f"无效的文档类型 {doc_kind!r}（仅允许 {sorted(VALID_DOC_KINDS)}）", code="INVALID_DOC_KIND")
    gt = str(governance_tier or "L1_OPERATIONAL").strip().upper()
    if gt not in VALID_GOVERNANCE_TIERS:
        raise InvariantError(
            f"无效的治理层级 {governance_tier!r}（仅允许 {sorted(VALID_GOVERNANCE_TIERS)}）",
            code="INVALID_GOVERNANCE_TIER",
        )
    aud = _clean_str_list(audience_roles) or ["*"]
    scope = _enforce_actor_rls_on_write(actor, _clean_str_dict(rls_scope))
    if "__public__" in aud and scope:
        raise InvariantError("对外公开文档（__public__）不得附带内部租户 rls_scope", code="PUBLIC_DOC_RLS_FORBIDDEN")

    existing = tx.query(KnowledgeDoc, slug=clean_slug)
    next_ver = max((int(d.version or 0) for d in existing), default=0) + 1
    did = str(doc_id or "").strip() or tx.next_id(KnowledgeDoc, prefix="DOC-")
    tx.add(
        KnowledgeDoc(
            doc_id=did,
            slug=clean_slug,
            version=next_ver,
            title=clean_title,
            doc_kind=ck,
            governance_tier=gt,
            summary=str(summary or "").strip(),
            content_md=str(content_md or ""),
            attachments=_clean_attachments(attachments),
            audience_roles=aud,
            rls_scope=scope,
            mandatory_on_dock=bool(mandatory_on_dock),
            linked_entities=_clean_str_list(linked_entities),
            derived_from_case_ids=_clean_str_list(derived_from_case_ids),
            owner_role=str(owner_role or (actor.role if actor else "")).strip(),
            review_by_at=review_by_at,
            status="DRAFT",
            created_by=actor.actor_id if actor is not None else "",
            created_at=tx.now,
        )
    )
    return did


def create_episode_case_draft(
    tx: TxContext,
    *,
    title: Annotated[str, field(description="判例或事故复盘标题")],
    context_summary: Annotated[str, field(description="当时面临的边界情境摘要")],
    lesson_learned: Annotated[str, field(description="后续同类场景行动指引或避坑警示")],
    outcome_kind: Annotated[str, field(description="判例性质（PRECEDENT/ANTI_PATTERN/OBSERVATION）")] = "PRECEDENT",
    anchor_entity: Annotated[str, field(description="锚定结构化业务对象名")] = "",
    anchor_id: Annotated[str, field(description="锚定具体单据主键")] = "",
    source_kind: Annotated[str, field(description="原始轨迹类型（work_item/counter_thread/ledger/manual）")] = "",
    source_id: Annotated[str, field(description="原始轨迹编号")] = "",
    decision_rationale: Annotated[str, field(description="当时决策与裁决依据")] = "",
    tags: Annotated[list[str] | str | None, field(description="结构化检索标签")] = None,
    attachments: Annotated[list[dict[str, Any]] | None, field(description="关键现场截图或凭证")] = None,
    audience_roles: Annotated[list[str] | str | None, field(description="可见岗位清单（严禁包含 __public__）")] = None,
    rls_scope: Annotated[dict[str, str] | None, field(description="数据范围隔离标签")] = None,
    consolidated_doc_ids: Annotated[list[str] | str | None, field(description="已巩固吸收到的规范文档编号")] = None,
    case_id: Annotated[str, field(description="判例编号（留空自动生成）")] = "",
    actor: Actor | None = None,
) -> str:
    """提报一条企业情景判例或事故复盘草稿（初始状态为 DRAFT，须经授权岗位核准入库后方可检索复用）。"""
    clean_title = str(title or "").strip()
    clean_ctx = str(context_summary or "").strip()
    clean_lesson = str(lesson_learned or "").strip()
    if not clean_title:
        raise InvariantError("判例标题不能为空", code="EMPTY_CASE_TITLE")
    if not clean_ctx or not clean_lesson:
        raise InvariantError("情景判例必须填写情境摘要与复盘教训", code="INCOMPLETE_CASE")
    ok = str(outcome_kind or "PRECEDENT").strip().upper()
    if ok not in VALID_OUTCOME_KINDS:
        raise InvariantError(f"无效的判例性质 {outcome_kind!r}（仅允许 {sorted(VALID_OUTCOME_KINDS)}）", code="INVALID_OUTCOME_KIND")
    aud = _clean_str_list(audience_roles) or ([actor.role] if actor and actor.role not in ("admin", "__public__") else ["*"])
    if "__public__" in aud:
        raise InvariantError(
            "安全红线禁止将情景判例暴露给公开访客（__public__）",
            code="PUBLIC_EPISODE_CASE_FORBIDDEN",
        )
    scope = _enforce_actor_rls_on_write(actor, _clean_str_dict(rls_scope))
    cid = str(case_id or "").strip() or tx.next_id(EpisodeCase, prefix="CASE-")
    tx.add(
        EpisodeCase(
            case_id=cid,
            title=clean_title,
            outcome_kind=ok,
            anchor_entity=str(anchor_entity or "").strip(),
            anchor_id=str(anchor_id or "").strip(),
            source_kind=str(source_kind or "").strip(),
            source_id=str(source_id or "").strip(),
            context_summary=clean_ctx,
            decision_rationale=str(decision_rationale or "").strip(),
            lesson_learned=clean_lesson,
            tags=_clean_str_list(tags),
            attachments=_clean_attachments(attachments),
            audience_roles=aud,
            rls_scope=scope,
            consolidated_doc_ids=_clean_str_list(consolidated_doc_ids),
            status="DRAFT",
            created_by=actor.actor_id if actor is not None else "",
            created_at=tx.now,
        )
    )
    return cid
