"""Runtime IAM / ActorDirectory (PSM Body Infrastructure — strictly outside pure PIM).

Why this lives in Runtime (PSM) instead of Domain (PIM):
* Pure PIM (``domain/``) declares abstract ``Role``s and ``AgentInterface(organ)`` terminals
  so one ontology blueprint is reusable across any organization.
* Runtime (PSM) hosts the concrete personnel / agent roster (``ActorRecord``):
  - Day 1 (out of the box): persisted in the built-in system table ``ontology_actors``
    (sibling to ``ontology_ledger`` and ``ontology_outbox``, never a domain business Entity).
  - Day 2 (enterprise production): AI-FDE binds an external enterprise directory adapter
    (Feishu Org Directory / WeCom / LDAP / Okta) via ``runtime.bind_actor_directory(...)``
    without touching a single line of ``domain/``.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Literal, Mapping, Protocol

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Column, DateTime, MetaData, String, Table, Text, select

from ..dsl import Actor
from ..errors import GovernanceViolationError, NotFoundError, PermissionDeniedError
from .security import RESERVED_SYSTEM_ROLES, rls_scope_matches

if TYPE_CHECKING:
    from .engine import OntologyRuntime


class ActorRecord(BaseModel):
    """Concrete on-duty personnel or agent instance bound to a Role or Organ terminal."""

    model_config = ConfigDict(frozen=True)

    actor_id: str
    display_name: str
    actor_type: Literal["human", "agent"] = "human"
    target_kind: Literal["role", "organ"]
    target_name: str
    rls_tags: dict[str, str] = Field(default_factory=dict)
    external_identity: str = ""
    status: Literal["active", "disabled"] = "active"
    created_at: str = ""
    updated_at: str = ""


class ActorDirectory(Protocol):
    """Pluggable enterprise IAM directory protocol (default SQLite table or Feishu/LDAP adapter)."""

    def get(self, actor_id: str) -> ActorRecord | None: ...

    def find_by_name(
        self,
        display_name: str,
        *,
        target_name: str | None = None,
    ) -> list[ActorRecord]: ...

    def find_by_external_identity(
        self,
        external_identity: str,
        *,
        target_name: str | None = None,
        include_disabled: bool = False,
    ) -> list[ActorRecord]: ...

    def list(
        self,
        *,
        target_name: str | None = None,
        target_kind: Literal["role", "organ"] | None = None,
        include_disabled: bool = False,
        rls_tags: Mapping[str, str] | None = None,
        by_actor: Actor | None = None,
    ) -> list[ActorRecord]: ...

    def register(
        self,
        *,
        display_name: str,
        target_name: str,
        actor_id: str | None = None,
        actor_type: Literal["human", "agent"] = "human",
        target_kind: Literal["role", "organ"] | None = None,
        rls_tags: Mapping[str, str] | None = None,
        external_identity: str = "",
        by_actor: Actor | None = None,
    ) -> ActorRecord: ...

    def update(
        self,
        actor_id: str,
        *,
        display_name: str | None = None,
        rls_tags: Mapping[str, str] | None = None,
        external_identity: str | None = None,
        status: Literal["active", "disabled"] | None = None,
        by_actor: Actor | None = None,
    ) -> ActorRecord: ...

    def disable(self, actor_id: str, *, by_actor: Actor | None = None) -> ActorRecord: ...

    def enable(self, actor_id: str, *, by_actor: Actor | None = None) -> ActorRecord: ...


def build_actors_table(meta: MetaData) -> Table:
    """Define the built-in ``ontology_actors`` PSM system table."""
    return Table(
        "ontology_actors",
        meta,
        Column("actor_id", String, primary_key=True),
        Column("display_name", String, nullable=False, index=True),
        Column("actor_type", String, nullable=False, default="human"),
        Column("target_kind", String, nullable=False, index=True),
        Column("target_name", String, nullable=False, index=True),
        Column("rls_tags_json", Text, nullable=False, default="{}"),
        Column("external_identity", String, nullable=False, default=""),
        Column("status", String, nullable=False, default="active", index=True),
        Column("created_at", DateTime, nullable=False),
        Column("updated_at", DateTime, nullable=False),
    )


def _auto_actor_id(actor_type: str, target_name: str, display_name: str) -> str:
    prefix = "agent" if actor_type == "agent" else "human"
    ascii_slug = re.sub(r"[^a-z0-9]+", "_", display_name.strip().lower()).strip("_")
    if ascii_slug:
        return f"{prefix}:{ascii_slug}"
    return f"{prefix}:{target_name.lower()}_{uuid.uuid4().hex[:6]}"


class SQLActorDirectory:
    """Default ``ActorDirectory`` persisted in ``OntologyRuntime``'s ``ontology_actors`` system table."""

    def __init__(self, runtime: "OntologyRuntime", actors_tbl: Table) -> None:
        self._runtime = runtime
        self._tbl = actors_tbl

    @staticmethod
    def _row_to_record(row: Mapping[str, Any]) -> ActorRecord:
        raw_rls = row.get("rls_tags_json")
        rls = dict(json.loads(raw_rls)) if raw_rls else {}
        c_at = row.get("created_at")
        u_at = row.get("updated_at")
        return ActorRecord(
            actor_id=str(row["actor_id"]),
            display_name=str(row["display_name"]),
            actor_type="agent" if str(row.get("actor_type") or "human") == "agent" else "human",
            target_kind="organ" if str(row.get("target_kind") or "role") == "organ" else "role",
            target_name=str(row["target_name"]),
            rls_tags={str(k): str(v) for k, v in rls.items()},
            external_identity=str(row.get("external_identity") or ""),
            status="disabled" if str(row.get("status") or "active") == "disabled" else "active",
            created_at=c_at.isoformat() if hasattr(c_at, "isoformat") else str(c_at or ""),
            updated_at=u_at.isoformat() if hasattr(u_at, "isoformat") else str(u_at or ""),
        )

    def _infer_and_validate_target(
        self,
        target_name: str,
        target_kind: Literal["role", "organ"] | None,
    ) -> Literal["role", "organ"]:
        tname = str(target_name or "").strip()
        if not tname or tname in RESERVED_SYSTEM_ROLES:
            raise PermissionDeniedError(
                f"Cannot register actor for reserved/empty target {tname!r}",
                code="ADMIN_ROLE_FORBIDDEN",
            )
        onto = self._runtime.ontology
        if tname in onto.roles:
            if target_kind is not None and target_kind != "role":
                raise GovernanceViolationError(
                    f"Target {tname!r} is an internal Role, not target_kind={target_kind!r}",
                    code="ACTOR_TARGET_KIND_MISMATCH",
                )
            return "role"
        if tname in onto.agent_interfaces:
            aspec = onto.agent_interfaces[tname]
            if aspec.trust == "counterparty":
                raise GovernanceViolationError(
                    f"External counterparty {tname!r} is outside enterprise IAM; only internal Roles or trust='organ' terminals can register actors",
                    code="ACTOR_COUNTERPARTY_FORBIDDEN",
                )
            if target_kind is not None and target_kind != "organ":
                raise GovernanceViolationError(
                    f"Target {tname!r} is an AgentInterface(organ), not target_kind={target_kind!r}",
                    code="ACTOR_TARGET_KIND_MISMATCH",
                )
            return "organ"
        available = sorted(onto.roles.keys()) + sorted(
            k for k, v in onto.agent_interfaces.items() if v.trust == "organ"
        )
        raise NotFoundError(
            f"Unknown actor target {tname!r}; expected an internal Role or organ AgentInterface from {available}",
            code="UNKNOWN_ACTOR_TARGET",
        )

    def get(self, actor_id: str) -> ActorRecord | None:
        with self._runtime.engine.connect() as conn:
            row = conn.execute(
                select(self._tbl).where(self._tbl.c.actor_id == str(actor_id))
            ).mappings().first()
        return self._row_to_record(row) if row is not None else None

    def find_by_name(
        self,
        display_name: str,
        *,
        target_name: str | None = None,
    ) -> list[ActorRecord]:
        name_q = str(display_name or "").strip()
        if not name_q:
            return []
        stmt = select(self._tbl).where(self._tbl.c.display_name == name_q)
        if target_name is not None:
            stmt = stmt.where(self._tbl.c.target_name == str(target_name))
        with self._runtime.engine.connect() as conn:
            rows = conn.execute(stmt).mappings().all()
        return [self._row_to_record(r) for r in rows]

    def find_by_external_identity(
        self,
        external_identity: str,
        *,
        target_name: str | None = None,
        include_disabled: bool = False,
    ) -> list[ActorRecord]:
        ext_q = str(external_identity or "").strip()
        if not ext_q:
            return []
        stmt = select(self._tbl).where(self._tbl.c.external_identity == ext_q)
        if target_name is not None:
            stmt = stmt.where(self._tbl.c.target_name == str(target_name))
        if not include_disabled:
            stmt = stmt.where(self._tbl.c.status == "active")
        with self._runtime.engine.connect() as conn:
            rows = conn.execute(stmt).mappings().all()
        return [self._row_to_record(r) for r in rows]

    def list(
        self,
        *,
        target_name: str | None = None,
        target_kind: Literal["role", "organ"] | None = None,
        include_disabled: bool = False,
        rls_tags: Mapping[str, str] | None = None,
        by_actor: Actor | None = None,
    ) -> list[ActorRecord]:
        stmt = select(self._tbl).order_by(self._tbl.c.target_name.asc(), self._tbl.c.display_name.asc())
        if target_name is not None:
            stmt = stmt.where(self._tbl.c.target_name == str(target_name))
        if target_kind is not None:
            stmt = stmt.where(self._tbl.c.target_kind == str(target_kind))
        if not include_disabled:
            stmt = stmt.where(self._tbl.c.status == "active")
        with self._runtime.engine.connect() as conn:
            rows = conn.execute(stmt).mappings().all()
        records = [self._row_to_record(r) for r in rows]
        if by_actor is not None and not self._runtime._is_rls_unscoped(by_actor):
            records = [rec for rec in records if rls_scope_matches(by_actor, rec.rls_tags)]
        if rls_tags:
            filter_actor = Actor(
                actor_id="__filter__",
                role="__filter__",
                rls_tags={str(k): str(v) for k, v in rls_tags.items() if v is not None},
            )
            records = [rec for rec in records if rls_scope_matches(filter_actor, rec.rls_tags)]
        return records

    def register(
        self,
        *,
        display_name: str,
        target_name: str,
        actor_id: str | None = None,
        actor_type: Literal["human", "agent"] = "human",
        target_kind: Literal["role", "organ"] | None = None,
        rls_tags: Mapping[str, str] | None = None,
        external_identity: str = "",
        by_actor: Actor | None = None,
    ) -> ActorRecord:
        if by_actor is not None and by_actor.role not in ("admin", "system"):
            raise PermissionDeniedError(
                f"Role {by_actor.role!r} cannot mutate Runtime ActorDirectory; admin privilege required",
                code="IAM_ADMIN_REQUIRED",
            )
        clean_name = str(display_name or "").strip()
        if not clean_name:
            raise GovernanceViolationError("Actor display_name must not be blank", code="INVALID_ACTOR_NAME")
        eff_kind = self._infer_and_validate_target(target_name, target_kind)
        eff_id = str(actor_id or "").strip() or _auto_actor_id(actor_type, target_name, clean_name)
        clean_rls = {str(k): str(v) for k, v in dict(rls_tags or {}).items() if str(k).strip()}
        if any(v.strip() == "*" for v in clean_rls.values()):
            raise GovernanceViolationError(
                "Wildcard '*' RLS tags are forbidden in Runtime ActorDirectory",
                code="INVALID_ACTOR_RLS",
            )
        now = datetime.now(timezone.utc)
        audit_actor = by_actor or Actor(actor_id="system:iam", role="system")
        with self._runtime.engine.begin() as conn:
            existing = conn.execute(
                select(self._tbl).where(self._tbl.c.actor_id == eff_id)
            ).mappings().first()
            if existing is not None:
                raise GovernanceViolationError(
                    f"Actor {eff_id!r} already exists (display_name={existing['display_name']!r}); use update() instead",
                    code="ACTOR_ALREADY_EXISTS",
                )
            conn.execute(
                self._tbl.insert().values(
                    actor_id=eff_id,
                    display_name=clean_name,
                    actor_type=actor_type,
                    target_kind=eff_kind,
                    target_name=target_name,
                    rls_tags_json=json.dumps(clean_rls, ensure_ascii=False, sort_keys=True),
                    external_identity=str(external_identity or "").strip(),
                    status="active",
                    created_at=now,
                    updated_at=now,
                )
            )
            self._runtime._append_ledger(
                run_id=f"iam_reg_{uuid.uuid4().hex[:10]}",
                actor=audit_actor,
                action_name="iam:register_actor",
                params={
                    "actor_id": eff_id,
                    "display_name": clean_name,
                    "actor_type": actor_type,
                    "target_kind": eff_kind,
                    "target_name": target_name,
                    "rls_tags": clean_rls,
                },
                diffs=(),
                status="COMMITTED",
                conn=conn,
            )
        rec = self.get(eff_id)
        assert rec is not None
        return rec

    def update(
        self,
        actor_id: str,
        *,
        display_name: str | None = None,
        rls_tags: Mapping[str, str] | None = None,
        external_identity: str | None = None,
        status: Literal["active", "disabled"] | None = None,
        by_actor: Actor | None = None,
    ) -> ActorRecord:
        if by_actor is not None and by_actor.role not in ("admin", "system"):
            raise PermissionDeniedError(
                f"Role {by_actor.role!r} cannot mutate Runtime ActorDirectory; admin privilege required",
                code="IAM_ADMIN_REQUIRED",
            )
        existing = self.get(actor_id)
        if existing is None:
            raise NotFoundError(f"Actor {actor_id!r} not found", code="ACTOR_NOT_FOUND")
        updates: dict[str, Any] = {"updated_at": datetime.now(timezone.utc)}
        if display_name is not None:
            clean_name = str(display_name).strip()
            if not clean_name:
                raise GovernanceViolationError("Actor display_name must not be blank", code="INVALID_ACTOR_NAME")
            updates["display_name"] = clean_name
        if rls_tags is not None:
            clean_rls = {str(k): str(v) for k, v in dict(rls_tags).items() if str(k).strip()}
            if any(v.strip() == "*" for v in clean_rls.values()):
                raise GovernanceViolationError(
                    "Wildcard '*' RLS tags are forbidden in Runtime ActorDirectory",
                    code="INVALID_ACTOR_RLS",
                )
            updates["rls_tags_json"] = json.dumps(clean_rls, ensure_ascii=False, sort_keys=True)
        if external_identity is not None:
            updates["external_identity"] = str(external_identity).strip()
        if status is not None:
            if status not in ("active", "disabled"):
                raise GovernanceViolationError(f"Invalid actor status {status!r}", code="INVALID_ACTOR_STATUS")
            updates["status"] = status
        audit_actor = by_actor or Actor(actor_id="system:iam", role="system")
        with self._runtime.engine.begin() as conn:
            conn.execute(self._tbl.update().where(self._tbl.c.actor_id == actor_id).values(**updates))
            self._runtime._append_ledger(
                run_id=f"iam_upd_{uuid.uuid4().hex[:10]}",
                actor=audit_actor,
                action_name="iam:update_actor",
                params={"actor_id": actor_id, **{k: v for k, v in updates.items() if k != "updated_at"}},
                diffs=(),
                status="COMMITTED",
                conn=conn,
            )
        rec = self.get(actor_id)
        assert rec is not None
        return rec

    def disable(self, actor_id: str, *, by_actor: Actor | None = None) -> ActorRecord:
        return self.update(actor_id, status="disabled", by_actor=by_actor)

    def enable(self, actor_id: str, *, by_actor: Actor | None = None) -> ActorRecord:
        return self.update(actor_id, status="active", by_actor=by_actor)


def resolve_session_actor(
    directory: ActorDirectory,
    actor_ref: str | None,
    *,
    target_name: str,
    target_kind: Literal["role", "organ"],
    require_registered: bool = False,
) -> ActorRecord | None:
    """Resolve an ``actor_id`` or human ``display_name`` against the Runtime ``ActorDirectory``."""
    ref = str(actor_ref or "").strip()
    if not ref:
        return None
    rec = directory.get(ref)
    if rec is None:
        matches = directory.find_by_name(ref, target_name=target_name)
        if len(matches) == 1:
            rec = matches[0]
        elif len(matches) > 1:
            ids = [m.actor_id for m in matches]
            raise GovernanceViolationError(
                f"Ambiguous actor display_name {ref!r} under {target_name!r}; specify exact actor_id from {ids}",
                code="AMBIGUOUS_ACTOR_NAME",
            )
        else:
            global_matches = directory.find_by_name(ref)
            if len(global_matches) == 1:
                rec = global_matches[0]

    if rec is None:
        if require_registered:
            raise PermissionDeniedError(
                f"Actor {ref!r} is not registered in ActorDirectory for {target_name!r}",
                code="ACTOR_NOT_REGISTERED",
            )
        return None

    if rec.status != "active":
        raise PermissionDeniedError(
            f"Actor {rec.display_name!r} ({rec.actor_id}) is disabled and cannot open a session",
            code="ACTOR_DISABLED",
        )
    if rec.target_name != target_name or rec.target_kind != target_kind:
        raise PermissionDeniedError(
            f"Actor {rec.display_name!r} ({rec.actor_id}) belongs to {rec.target_kind}:{rec.target_name!r}, "
            f"not {target_kind}:{target_name!r}",
            code="ACTOR_ROLE_MISMATCH",
        )
    return rec
