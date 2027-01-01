"""M2 Virtual Society Host & Multi-Ontology Registry Instantiation (RFC-0010 §4).

100% Domain-Agnostic M2 Infrastructure (ZERO industry/entity hardcoding):
* ``OntologyRegistry`` -- Discovers M1 Ontology blueprints from both installed standard
  library packs and workspace domain directories, and validates diamond-safe single or
  multi-ontology composition via ``Ontology(..., extends=...)``.
* ``WorldSociety`` -- Persistent multi-world society container owning a single shared
  ``relay.sqlite3`` (world catalog, cross-world bindings, authoritative CRL, messages,
  and events) plus isolated per-instance world directories ``worlds/<instance_id>/``.
* ``build_society_world_runtime`` -- Generic M2 runtime factory booting any single
  pure-PIM or multi-ontology composed world from its sibling ``world_spec.json``.
"""

from __future__ import annotations

import hashlib
import importlib
import inspect
import json
import os
import re
import shutil
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal, Mapping, Sequence

from pydantic import BaseModel, Field

from ..dsl import Actor, Ontology
from ..errors import GovernanceViolationError, NotFoundError
from ..world import WorldRef, make_world_uri
from .engine import OntologyRuntime
from .loader import infer_project_root, load_fresh_runtime_module
from .relay import SQLiteFederationRelay

SubjectCategory = Literal["individual", "enterprise", "institution", "general"]

SOCIETY_DIR_ENV = "OO_SOCIETY_DIR"
_SLUG_RE = re.compile(r"[^a-zA-Z0-9_-]+")
_EXPLICIT_INSTANCE_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}$")
_INDIVIDUAL_TAGS = frozenset({"individual", "household", "person", "sovereign_person", "party_pool"})
_INSTITUTION_TAGS = frozenset(
    {
        "regulatory",
        "fiscal",
        "treasury",
        "clearing",
        "banking",
        "governance",
        "tax",
        "compliance",
        "capital_market",
        "public_goods",
        "institution",
        "jurisdiction",
    }
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _short_label(doc: str | None, fallback: str) -> str:
    raw = (doc or "").strip().splitlines()[0].strip() if doc else ""
    if not raw:
        return fallback
    has_cjk = lambda s: any("\u4e00" <= ch <= "\u9fff" for ch in s)
    parts = [p.strip() for p in re.split(r"[：:—（(）)]", raw) if p.strip()]
    if parts:
        # Prefer a concise CJK segment when a docstring is bilingual (e.g. "English: 中文岗位名")
        if has_cjk(raw) and not has_cjk(parts[0]):
            for seg in parts[1:]:
                if has_cjk(seg):
                    return seg
        return parts[0]
    return fallback


def _sanitize_slug(raw: str, prefix: str = "world") -> str:
    cleaned = _SLUG_RE.sub("_", str(raw or "").strip()).strip("_").lower()
    if cleaned and cleaned[0].isalnum():
        return cleaned[:48]
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def resolve_default_society_dir(
    *,
    society_dir: str | Path | None = None,
    session_store_path: str | Path | None = None,
    workspace_root: str | Path | None = None,
) -> Path:
    """Resolve the canonical persistent directory for the active Virtual Society."""
    if society_dir:
        return Path(society_dir).expanduser().resolve()
    env_dir = os.environ.get(SOCIETY_DIR_ENV, "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    if session_store_path:
        return Path(session_store_path).expanduser().resolve().parent / "society"
    ws = Path(workspace_root).expanduser().resolve() if workspace_root else Path.cwd().resolve()
    ws_hash = hashlib.sha256(str(ws).encode("utf-8")).hexdigest()[:12]
    return Path.home() / ".openontology" / "societies" / ws_hash


class RegistryEntry(BaseModel):
    """Metadata descriptor for one M1 Ontology blueprint registered in ``OntologyRegistry``."""

    ontology_id: str
    name: str
    label: str
    source: Literal["stdlib", "workspace"]
    layer: str = "workspace"
    category: SubjectCategory = "enterprise"
    module_path: str = ""
    runtime_module: str = ""
    description: str = ""
    entity_count: int = 0
    role_count: int = 0
    roles: list[dict[str, str]] = Field(default_factory=list)
    provides_services: list[str] = Field(default_factory=list)
    requires_services: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    has_runtime: bool = False


class SocietyWorldRecord(BaseModel):
    """Persistent registry entry for one instantiated ``WorldInstance`` inside a ``WorldSociety``."""

    instance_id: str
    world_uri: str
    display_name: str
    category: SubjectCategory = "enterprise"
    ontology_name: str
    ontology_ids: list[str] = Field(default_factory=list)
    runtime_module: str
    db_path: str
    default_role: str = ""
    default_actor_id: str = ""
    roles: list[dict[str, str]] = Field(default_factory=list)
    public_roles: list[dict[str, str]] = Field(default_factory=list)
    public_services: list[str] = Field(default_factory=list)
    unbound_requires: list[str] = Field(default_factory=list)
    created_at: str = ""
    updated_at: str = ""


def _infer_category(onto: Ontology, tags: Sequence[str] = (), *, source: str = "workspace") -> SubjectCategory:
    low_tags = {str(t).strip().lower() for t in tags if str(t).strip()}
    if low_tags & _INDIVIDUAL_TAGS:
        return "individual"
    # Structural fact: pooled party entity carrying rls_tag + unscoped steward role -> individual pool
    has_party_rls = any(
        getattr(e, "__oo_archetype__", None) == "party" and bool(getattr(e, "__oo_rls__", ()))
        for e in onto.entities.values()
    )
    has_unscoped_steward = any(getattr(r, "rls_unscoped", False) for r in onto.roles.values())
    if has_party_rls and has_unscoped_steward:
        return "individual"
    if "enterprise" in low_tags:
        return "enterprise"
    if low_tags & _INSTITUTION_TAGS:
        return "institution"
    if source == "stdlib" and "l2" in low_tags:
        return "institution"
    return "enterprise"


def _extract_ontology_from_module(mod: Any) -> Ontology | None:
    seen_ids: set[int] = set()
    ontos: list[Ontology] = []
    for v in vars(mod).values():
        if isinstance(v, Ontology) and id(v) not in seen_ids:
            seen_ids.add(id(v))
            ontos.append(v)
    if not ontos:
        return None
    if len(ontos) == 1:
        return ontos[0]
    for name in ("ontology", "domain", "onto"):
        val = getattr(mod, name, None)
        if isinstance(val, Ontology):
            return val
    # Exclude ontologies that are merely imported parent bases of a composite Ontology in the same module
    imported_parent_ids: set[int] = set()
    for o in ontos:
        for p in getattr(o, "parents", ()):
            imported_parent_ids.add(id(p))
    top_level = [o for o in ontos if id(o) not in imported_parent_ids] or ontos
    mod_file = str(getattr(mod, "__file__", "") or "").lower()
    top_level.sort(
        key=lambda o: (
            1 if (o.name and o.name.lower() in mod_file) else 0,
            len(getattr(o, "parents", ())),
            len(o.entities),
            len(o.services) + len(o.roles),
        ),
        reverse=True,
    )
    return top_level[0]


def _summarize_ontology(
    *,
    ontology_id: str,
    onto: Ontology,
    source: Literal["stdlib", "workspace"],
    layer: str,
    module_path: str,
    runtime_module: str = "",
    tags: Sequence[str] = (),
    description: str = "",
) -> RegistryEntry:
    desc = (description or onto.description or onto.name).strip()
    non_public_roles = [
        {"name": rname, "label": _short_label(rspec.description, rname)}
        for rname, rspec in sorted(onto.roles.items())
        if not rspec.public
    ]
    return RegistryEntry(
        ontology_id=ontology_id,
        name=onto.name,
        label=_short_label(desc, onto.name),
        source=source,
        layer=layer,
        category=_infer_category(onto, tags, source=source),
        module_path=module_path,
        runtime_module=runtime_module,
        description=desc,
        entity_count=len([e for e in onto.entities if e not in ("WorkItem", "WorkItemGroup")]),
        role_count=len(non_public_roles),
        roles=non_public_roles,
        provides_services=sorted(onto.public_services.keys()),
        requires_services=sorted(onto.service_interfaces.keys()),
        tags=[str(t) for t in tags],
        has_runtime=bool(runtime_module),
    )


class OntologyRegistry:
    """Unified M1 Ontology Blueprint Catalog (installed standard library + workspace domains)."""

    def __init__(self, workspace_root: str | Path | None = None) -> None:
        self.workspace_root: Path = Path(workspace_root).expanduser().resolve() if workspace_root else Path.cwd().resolve()

    def _discover_stdlib(self) -> tuple[dict[str, RegistryEntry], dict[str, Ontology]]:
        entries: dict[str, RegistryEntry] = {}
        ontos: dict[str, Ontology] = {}
        try:
            reg_mod = importlib.import_module("openontology_stdlib.registry")
            get_reg_fn = getattr(reg_mod, "default_stdlib_registry", None)
            if not callable(get_reg_fn):
                return entries, ontos
            stdlib_reg = get_reg_fn()
            stdlib_dir = Path(reg_mod.__file__).resolve().parent if getattr(reg_mod, "__file__", None) else None
            for pack in stdlib_reg.list_packs():
                oid = f"stdlib:{pack.pack_id}"
                rt_mod = ""
                if stdlib_dir is not None:
                    cand_rt = stdlib_dir / f"{pack.pack_id}_runtime.py"
                    if cand_rt.is_file():
                        rt_mod = f"openontology_stdlib.{pack.pack_id}_runtime"
                tags = list(getattr(pack, "tags", ()) or ())
                if getattr(pack, "layer", ""):
                    tags.append(str(pack.layer).lower())
                entries[oid] = _summarize_ontology(
                    ontology_id=oid,
                    onto=pack.ontology,
                    source="stdlib",
                    layer=str(getattr(pack, "layer", "L1")),
                    module_path=str(getattr(pack, "module_path", "")),
                    runtime_module=rt_mod,
                    tags=tags,
                    description=str(getattr(pack, "description", "")),
                )
                ontos[oid] = pack.ontology
        except Exception:
            pass
        return entries, ontos

    def _discover_workspace(self) -> tuple[dict[str, RegistryEntry], dict[str, Ontology]]:
        entries: dict[str, RegistryEntry] = {}
        ontos: dict[str, Ontology] = {}
        scan_roots: list[Path] = [self.workspace_root]
        ex_dir = self.workspace_root / "examples"
        if ex_dir.is_dir():
            scan_roots.append(ex_dir)

        seen_slugs: set[str] = set()
        seen_onto_names: set[str] = set()
        for root in scan_roots:
            if not root.is_dir():
                continue
            for child in sorted(root.iterdir()):
                if not child.is_dir() or child.name.startswith((".", "_")):
                    continue
                dom_dir = child / "domain"
                if not dom_dir.is_dir():
                    continue
                dom_files = sorted(p for p in dom_dir.glob("*.py") if p.name != "__init__.py")
                if not dom_files:
                    continue
                slug = child.name
                if slug in seen_slugs:
                    continue
                seen_slugs.add(slug)
                dom_path = dom_files[0].resolve()
                if len(dom_files) > 1:
                    for cand in dom_files:
                        low_stem = cand.stem.lower()
                        if slug.lower() in low_stem or any(k in low_stem for k in ("unified", "main", "all", "app")):
                            dom_path = cand.resolve()
                            break
                rt_path = ""
                rt_dir = child / "runtime"
                if rt_dir.is_dir():
                    rt_cands = sorted(p for p in rt_dir.glob("*.py") if p.name != "__init__.py")
                    # Prefer primary *_runtime.py exposing build_runtime
                    for rp in rt_cands:
                        txt = rp.read_text(encoding="utf-8", errors="ignore")
                        if "def build_runtime" in txt:
                            rt_path = str(rp.resolve())
                            break
                try:
                    mod = load_fresh_runtime_module(str(dom_path))
                    onto = _extract_ontology_from_module(mod)
                except Exception:
                    continue
                if onto is None:
                    continue
                non_wi_entities = [e for e in onto.entities if e not in ("WorkItem", "WorkItemGroup")]
                non_pub_roles = [r for r, s in onto.roles.items() if not s.public]
                if not non_wi_entities and not non_pub_roles:
                    continue
                if onto.name in seen_onto_names:
                    continue
                seen_onto_names.add(onto.name)
                mod_doc = ""
                if getattr(mod, "__doc__", None):
                    first_doc = str(mod.__doc__).strip().splitlines()[0].strip()
                    if first_doc:
                        mod_doc = re.sub(r"\s*(?:—|--)?\s*\(?pure\s+PIM[^)]*\)?\.?$", "", first_doc, flags=re.IGNORECASE).strip(" .—-")
                eff_desc = str(onto.description or "").strip() or mod_doc
                oid = f"workspace:{slug}"
                entries[oid] = _summarize_ontology(
                    ontology_id=oid,
                    onto=onto,
                    source="workspace",
                    layer="workspace",
                    module_path=str(dom_path),
                    runtime_module=rt_path,
                    tags=["workspace", slug],
                    description=eff_desc,
                )
                ontos[oid] = onto
        return entries, ontos

    def catalog(self) -> tuple[dict[str, RegistryEntry], dict[str, Ontology]]:
        std_e, std_o = self._discover_stdlib()
        ws_e, ws_o = self._discover_workspace()
        return {**ws_e, **std_e}, {**ws_o, **std_o}

    def list_entries(self, *, query: str = "", category: str | None = None) -> list[RegistryEntry]:
        entries, _ = self.catalog()
        q = str(query or "").strip().lower()
        cat = str(category or "").strip().lower()
        out: list[RegistryEntry] = []
        for entry in entries.values():
            if cat and entry.category != cat:
                continue
            if q:
                hay = f"{entry.ontology_id} {entry.name} {entry.label} {entry.description} {' '.join(entry.tags)}".lower()
                if q not in hay:
                    continue
            out.append(entry)
        # Prioritize Chinese-labeled blueprints & ready runtimes first, pushing bare English stubs to the bottom
        def _has_zh(s: str) -> bool:
            return any("\u4e00" <= ch <= "\u9fff" for ch in (s or ""))

        out.sort(key=lambda e: (0 if _has_zh(e.label) else 1, 0 if e.has_runtime else 1, 0 if e.source == "workspace" else 1, e.category, e.label))
        return out

    def compose_selected(
        self,
        *,
        name: str,
        ontology_ids: Sequence[str],
        description: str = "",
    ) -> tuple[Ontology, list[RegistryEntry]]:
        clean_ids = [str(x).strip() for x in (ontology_ids or ()) if str(x).strip()]
        if not clean_ids:
            raise GovernanceViolationError("实例化世界模型至少需要从本体论注册表选择 1 个本体论", code="EMPTY_ONTOLOGY_SELECTION")
        entries, ontos = self.catalog()
        selected_entries: list[RegistryEntry] = []
        selected_ontos: list[Ontology] = []
        seen: set[str] = set()
        for oid in clean_ids:
            # Allow shorthand bare pack_id or slug matching
            resolved_id = oid
            if resolved_id not in entries:
                for pfx in ("workspace:", "stdlib:"):
                    if f"{pfx}{oid}" in entries:
                        resolved_id = f"{pfx}{oid}"
                        break
            if resolved_id not in entries:
                raise NotFoundError(f"本体论注册表中未找到「{oid}」", code="UNKNOWN_REGISTRY_ONTOLOGY")
            if resolved_id in seen:
                continue
            seen.add(resolved_id)
            selected_entries.append(entries[resolved_id])
            selected_ontos.append(ontos[resolved_id])

        if len(selected_ontos) == 1:
            return selected_ontos[0], selected_entries

        # Multi-ontology diamond-safe composition + immediate conflict validation
        eff_desc = description or ("组合世界本体：" + " + ".join(e.label for e in selected_entries))
        try:
            composed = Ontology(name, description=eff_desc, extends=tuple(selected_ontos))
        except Exception as exc:
            raise GovernanceViolationError(
                f"所选多个本体论组合校验失败（存在命名或规则冲突）：{exc}",
                code="ONTOLOGY_COMPOSITION_CONFLICT",
            ) from exc
        return composed, selected_entries


def _build_runtime_with_society_args(
    runtime_module: str,
    *,
    db_url: str,
    adapter_state_dir: Path,
    relay_db_path: Path,
    instance_id: str,
    display_name: str,
    world_uri: str,
) -> OntologyRuntime:
    mod = load_fresh_runtime_module(runtime_module)
    fn = getattr(mod, "build_runtime", None)
    if not callable(fn):
        raise RuntimeError(f"Runtime module {runtime_module!r} does not expose build_runtime()")
    sig = inspect.signature(fn)
    kwargs: dict[str, Any] = {}
    if "db_url" in sig.parameters:
        kwargs["db_url"] = db_url
    elif "brain_db_url" in sig.parameters:
        kwargs["brain_db_url"] = db_url
    if "adapter_state_dir" in sig.parameters:
        kwargs["adapter_state_dir"] = str(adapter_state_dir)
    if "relay_db_path" in sig.parameters:
        kwargs["relay_db_path"] = str(relay_db_path)
    if "instance_id" in sig.parameters:
        kwargs["instance_id"] = instance_id
    if "display_name" in sig.parameters and display_name:
        kwargs["display_name"] = display_name
    if "world_uri" in sig.parameters and world_uri:
        kwargs["world_uri"] = world_uri
    return fn(**kwargs)


def build_society_world_runtime(
    brain_db_url: str = "sqlite:///:memory:",
    *,
    db_url: str | None = None,
    adapter_state_dir: str | Path | None = None,
    relay_db_path: str | Path | None = None,
    instance_id: str = "",
    display_name: str = "",
    world_uri: str = "",
) -> OntologyRuntime:
    """Generic M2 runtime factory for any single pure-PIM or multi-ontology composed society world.

    Reads ``world_spec.json`` adjacent to the world's SQLite file so M0 worker subprocesses
    and sandboxes transparently rebuild the exact composed ``Ontology``.
    """
    eff_url = str(db_url or brain_db_url)
    spec_path: Path | None = None
    if eff_url.startswith("sqlite:///") and ":memory:" not in eff_url:
        db_file = Path(eff_url[len("sqlite:///") :]).resolve()
        cand = db_file.parent / "world_spec.json"
        if cand.is_file():
            spec_path = cand
    if spec_path is None and adapter_state_dir:
        cand = Path(adapter_state_dir).resolve() / "world_spec.json"
        if cand.is_file():
            spec_path = cand
    if spec_path is None:
        raise RuntimeError(
            f"Cannot boot composed society world without world_spec.json adjacent to {eff_url!r}"
        )

    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    inst_id = instance_id or str(spec.get("instance_id") or "default")
    disp = display_name or str(spec.get("display_name") or inst_id)
    onto_name = str(spec.get("ontology_name") or inst_id)
    ws_root = spec.get("workspace_root") or str(Path.cwd())
    oid_list = list(spec.get("ontology_ids") or ())

    reg = OntologyRegistry(workspace_root=ws_root)
    onto, _entries = reg.compose_selected(name=onto_name, ontology_ids=oid_list, description=disp)
    eff_uri = world_uri or str(spec.get("world_uri") or make_world_uri(onto.name, inst_id))

    rt = OntologyRuntime(
        onto,
        db_url=eff_url,
        auto_dispatch=True,
        world_uri=eff_uri,
    )
    admin = Actor(actor_id="system:society_bootstrap", role="admin", unmasked=True)
    for rname, rspec in sorted(onto.roles.items()):
        if rspec.public:
            continue
        rt.bind_human_role(rspec.cls)
        aid = f"human:{rname.lower()}_default"
        if rt.actors.get(aid) is None:
            rt.actors.register(
                display_name=f"默认{_short_label(rspec.description, rname)}",
                actor_id=aid,
                target_name=rname,
                target_kind="role",
                rls_tags={},
                by_actor=admin,
            )

    rel_p: Path | None = None
    if os.environ.get("OO_FEDERATION_RELAY_MODE", "").strip() != "sandbox_intercept":
        if relay_db_path:
            rel_p = Path(relay_db_path).expanduser().resolve()
        else:
            env_rel = os.environ.get("OO_FEDERATION_RELAY_DB", "").strip()
            if env_rel:
                rel_p = Path(env_rel).expanduser().resolve()
    relay = SQLiteFederationRelay(rel_p) if rel_p is not None else None
    if relay is not None:
        relay.register_world(
            WorldRef(world_uri=eff_uri, display_name=disp, kind="ontology"),
            runtime_module="openontology.runtime.society",
            db_path=rt.db_url,
            provides={
                "roles": [r for r, s in sorted(onto.roles.items()) if not s.public],
                "services": sorted(onto.public_services.keys()),
                "agents": sorted(onto.public_roles.keys()),
                "category": str(spec.get("category") or "enterprise"),
                "ontology_ids": oid_list,
                "unbound_requires": sorted(onto.service_interfaces.keys()),
            },
        )
    rt._federation_relay = relay  # type: ignore[attr-defined]
    return rt


build_runtime = build_society_world_runtime


class WorldSociety:
    """Persistent Virtual Society host unifying world catalog, isolated DBs & single shared relay."""

    def __init__(
        self,
        root_dir: str | Path,
        *,
        society_id: str = "default",
        name: str = "默认虚拟社会",
        workspace_root: str | Path | None = None,
    ) -> None:
        self.root_dir = Path(root_dir).expanduser().resolve()
        self.root_dir.mkdir(parents=True, exist_ok=True)
        self.worlds_dir = self.root_dir / "worlds"
        self.worlds_dir.mkdir(parents=True, exist_ok=True)
        self.manifest_path = self.root_dir / "society.json"
        self.relay_path = self.root_dir / "relay.sqlite3"
        self.workspace_root = Path(workspace_root).expanduser().resolve() if workspace_root else Path.cwd().resolve()
        self._relay = SQLiteFederationRelay(self.relay_path)

        if not self.manifest_path.is_file():
            self._save_manifest(
                {
                    "society_id": society_id,
                    "name": name,
                    "created_at": _utc_now(),
                    "updated_at": _utc_now(),
                    "worlds": {},
                }
            )

    @property
    def relay(self) -> SQLiteFederationRelay:
        return self._relay

    def _load_manifest(self) -> dict[str, Any]:
        if not self.manifest_path.is_file():
            return {"society_id": "default", "name": "默认虚拟社会", "created_at": _utc_now(), "worlds": {}}
        try:
            data = json.loads(self.manifest_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("worlds", {})
                return data
        except Exception:
            pass
        return {"society_id": "default", "name": "默认虚拟社会", "created_at": _utc_now(), "worlds": {}}

    def _save_manifest(self, data: Mapping[str, Any]) -> None:
        payload = dict(data)
        payload["updated_at"] = _utc_now()
        tmp = self.manifest_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.manifest_path)

    def registry(self) -> OntologyRegistry:
        return OntologyRegistry(workspace_root=self.workspace_root)

    def world_db_path(self, instance_id: str) -> Path:
        slug = _sanitize_slug(instance_id)
        wdir = self.worlds_dir / slug
        wdir.mkdir(parents=True, exist_ok=True)
        return wdir / "brain.sqlite3"

    def get_world(self, instance_id: str) -> SocietyWorldRecord | None:
        mf = self._load_manifest()
        raw = (mf.get("worlds") or {}).get(str(instance_id))
        if not isinstance(raw, dict):
            return None
        return SocietyWorldRecord.model_validate(raw)

    def instantiate_world(
        self,
        *,
        ontology_ids: Sequence[str],
        instance_id: str = "",
        display_name: str = "",
        category: str = "",
    ) -> SocietyWorldRecord:
        """Instantiate a new sovereign ``WorldInstance`` in this Virtual Society from 1 or N ontologies."""
        reg = self.registry()
        clean_ids = [str(x).strip() for x in (ontology_ids or ()) if str(x).strip()]
        if not clean_ids:
            raise GovernanceViolationError("请至少选择 1 个本体论再实例化世界模型", code="EMPTY_ONTOLOGY_SELECTION")

        raw_inst_id = str(instance_id or "").strip()
        if raw_inst_id and not _EXPLICIT_INSTANCE_ID_RE.match(raw_inst_id):
            raise GovernanceViolationError(
                f"实例编号「{raw_inst_id}」格式不合法：仅允许英文字母、数字、下划线或连字符，且须以字母或数字开头（1–48 位），禁止包含路径分隔符、空格或特殊字符",
                code="INVALID_INSTANCE_ID",
            )

        # Validate & compose first (rejects incompatible multi-ontology selections BEFORE creating files!)
        tentative_slug = raw_inst_id.lower() if raw_inst_id else _sanitize_slug(display_name or clean_ids[0].split(":")[-1])
        composed_onto, selected_entries = reg.compose_selected(
            name=tentative_slug,
            ontology_ids=clean_ids,
            description=display_name,
        )

        mf = self._load_manifest()
        worlds_map: dict[str, Any] = dict(mf.get("worlds") or {})
        eff_inst_id = raw_inst_id.lower() if raw_inst_id else tentative_slug
        if eff_inst_id in worlds_map:
            if raw_inst_id:
                raise GovernanceViolationError(
                    f"虚拟社会中已存在编号为「{eff_inst_id}」的世界实例，请更换实例编号",
                    code="WORLD_INSTANCE_ALREADY_EXISTS",
                )
            eff_inst_id = f"{eff_inst_id}_{uuid.uuid4().hex[:4]}"

        eff_display = str(display_name or "").strip() or (
            selected_entries[0].label if len(selected_entries) == 1 else " + ".join(e.label for e in selected_entries)
        )
        clean_cat = str(category or "").strip()
        eff_cat: SubjectCategory = (
            clean_cat  # type: ignore[assignment]
            if clean_cat in ("individual", "enterprise", "institution", "general")
            else selected_entries[0].category
        )

        wdir = self.worlds_dir / eff_inst_id
        wdir.mkdir(parents=True, exist_ok=True)
        db_file = wdir / "brain.sqlite3"
        db_url = f"sqlite:///{db_file}"

        use_single_runtime = len(selected_entries) == 1 and bool(selected_entries[0].runtime_module)
        if use_single_runtime:
            rt_mod = selected_entries[0].runtime_module
            eff_onto_name = selected_entries[0].name
            eff_uri = make_world_uri(eff_onto_name, eff_inst_id)
            rt = _build_runtime_with_society_args(
                rt_mod,
                db_url=db_url,
                adapter_state_dir=wdir,
                relay_db_path=self.relay_path,
                instance_id=eff_inst_id,
                display_name=eff_display,
                world_uri=eff_uri,
            )
        else:
            rt_mod = "openontology.runtime.society"
            eff_onto_name = composed_onto.name
            eff_uri = make_world_uri(eff_onto_name, eff_inst_id)
            spec_payload = {
                "instance_id": eff_inst_id,
                "world_uri": eff_uri,
                "display_name": eff_display,
                "category": eff_cat,
                "ontology_name": eff_onto_name,
                "ontology_ids": [e.ontology_id for e in selected_entries],
                "workspace_root": str(self.workspace_root),
                "created_at": _utc_now(),
            }
            (wdir / "world_spec.json").write_text(
                json.dumps(spec_payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            rt = build_society_world_runtime(
                db_url=db_url,
                adapter_state_dir=wdir,
                relay_db_path=self.relay_path,
                instance_id=eff_inst_id,
                display_name=eff_display,
                world_uri=eff_uri,
            )

        try:
            actual_uri = rt.world_uri
            actual_onto = rt.ontology.name
            registered_actors = [a for a in rt.actors.list(include_disabled=False) if a.status == "active"]
            by_target: dict[str, list[Any]] = {}
            for rec in registered_actors:
                by_target.setdefault(rec.target_name, []).append(rec)

            non_public_roles = [
                (rname, rspec) for rname, rspec in rt.ontology.roles.items() if not rspec.public
            ]
            # Prefer roles with registered active actors first (matches workbench_harness ordering)
            non_public_roles.sort(key=lambda item: (0 if by_target.get(item[0]) else 1))
            roles_list = [
                {"name": rname, "label": _short_label(rspec.description, rname)}
                for rname, rspec in non_public_roles
            ]
            public_roles_list = [
                {"name": rname, "label": _short_label(rspec.description, rname)}
                for rname, rspec in sorted(rt.ontology.public_roles.items())
            ]
            public_services_list = sorted(
                sname
                for sname, sspec in rt.ontology.public_services.items()
                if (not sspec.implements)
                and any(
                    op.public and not op.is_webhook and not getattr(op, "ui_hidden", False)
                    for op in sspec.operations.values()
                )
            )
            def_role = roles_list[0]["name"] if roles_list else ""
            def_actor = by_target[def_role][0].actor_id if (def_role and by_target.get(def_role)) else ""
            unbound_req = sorted(
                sname
                for sname in rt.ontology.service_interfaces
                if sname not in getattr(rt, "_bindings", {})
            )
            # Ensure society relay world catalog has rich display_name + category + ontology_ids
            self._relay.register_world(
                WorldRef(
                    world_uri=actual_uri,
                    display_name=eff_display,
                    kind="pooled_ontology" if eff_cat == "individual" else "ontology",
                ),
                runtime_module=rt_mod,
                db_path=db_url,
                provides={
                    "roles": [r["name"] for r in roles_list],
                    "role_labels": {r["name"]: r["label"] for r in roles_list if r.get("name") and r.get("label")},
                    "services": sorted(rt.ontology.public_services.keys()),
                    "public_services": public_services_list,
                    "agents": sorted(rt.ontology.public_roles.keys()),
                    "public_roles": public_roles_list,
                    "category": eff_cat,
                    "instance_id": eff_inst_id,
                    "ontology_ids": [e.ontology_id for e in selected_entries],
                    "unbound_requires": unbound_req,
                },
            )
        finally:
            rt.close()

        now = _utc_now()
        record = SocietyWorldRecord(
            instance_id=eff_inst_id,
            world_uri=actual_uri,
            display_name=eff_display,
            category=eff_cat,
            ontology_name=actual_onto,
            ontology_ids=[e.ontology_id for e in selected_entries],
            runtime_module=rt_mod,
            db_path=str(db_file),
            default_role=def_role,
            default_actor_id=def_actor,
            roles=roles_list,
            public_roles=public_roles_list,
            public_services=public_services_list,
            unbound_requires=unbound_req,
            created_at=now,
            updated_at=now,
        )
        worlds_map[eff_inst_id] = record.model_dump(mode="json")
        mf["worlds"] = worlds_map
        self._save_manifest(mf)
        return record

    def delete_world(
        self,
        instance_id: str,
        *,
        reason: str = "主动注销世界实例",
    ) -> dict[str, Any]:
        """Permanently deregister & delete a society world instance with zero-gap CRL revocation.

        1. Verifies ``instance_id`` exists in manifest (raises ``NotFoundError`` otherwise);
        2. Collects the world's URI and any pooled logical subject URIs hosted in its DB;
        3. Synchronously revokes every non-revoked cross-world binding touching any affected URI
           in the authoritative ``relay_revocations`` CRL & ``relay_bindings`` table;
        4. Unregisters matching catalog entries from ``relay_worlds``;
        5. Removes the entry from ``society.json`` and safely deletes ``worlds/<instance_id>/``
           only after asserting strict parent-directory containment (path-traversal proof).
        """
        clean_id = str(instance_id or "").strip()
        if not clean_id:
            raise NotFoundError("instance_id 不能为空", code="SOCIETY_WORLD_NOT_FOUND")
        mf = self._load_manifest()
        worlds_map: dict[str, Any] = dict(mf.get("worlds") or {})
        raw_entry = worlds_map.get(clean_id)
        if not isinstance(raw_entry, dict):
            raise NotFoundError(
                f"虚拟社会中不存在编号为 {clean_id!r} 的世界实例",
                code="SOCIETY_WORLD_NOT_FOUND",
            )
        rec = SocietyWorldRecord.model_validate(raw_entry)
        clean_reason = str(reason or "").strip() or "主动注销世界实例"

        # Normalize DB path to locate any pooled logical subjects (e.g. individual pool) inside this world DB
        canon_db = ""
        if rec.db_path and ":memory:" not in rec.db_path:
            raw_db = rec.db_path[len("sqlite:///") :] if rec.db_path.startswith("sqlite:///") else rec.db_path
            try:
                canon_db = str(Path(raw_db).expanduser().resolve())
            except Exception:
                canon_db = raw_db

        affected_uris: set[str] = {rec.world_uri} if rec.world_uri else set()
        for rw in self._relay.list_worlds():
            wuri = str(rw.get("world_uri") or "")
            prov = rw.get("provides") if isinstance(rw.get("provides"), dict) else {}
            raw_rw_db = str(rw.get("db_path") or "")
            rw_clean = raw_rw_db[len("sqlite:///") :] if raw_rw_db.startswith("sqlite:///") else raw_rw_db
            rw_canon = ""
            if rw_clean and ":memory:" not in rw_clean:
                try:
                    rw_canon = str(Path(rw_clean).expanduser().resolve())
                except Exception:
                    rw_canon = rw_clean
            if (
                wuri == rec.world_uri
                or str(prov.get("instance_id") or "") == rec.instance_id
                or (canon_db and rw_canon and rw_canon == canon_db)
            ):
                if wuri:
                    affected_uris.add(wuri)

        # Zero-gap CRL revocation for every non-revoked cross-world binding touching this world or its pooled subjects
        revoked_bindings: list[str] = []
        for b in self._relay.list_bindings(include_revoked=True):
            if b.status == "revoked":
                continue
            if b.host_world_uri in affected_uris or b.bound_world_uri in affected_uris:
                revoker = b.host_world_uri if b.host_world_uri in affected_uris else b.bound_world_uri
                self._relay.revoke_in_crl(
                    revoker_world_uri=revoker,
                    host_world_uri=b.host_world_uri,
                    bound_world_uri=b.bound_world_uri,
                    slot_name=b.slot_name,
                    binding_id=b.binding_id,
                    reason=clean_reason,
                )
                revoked_bindings.append(b.binding_id)

        unregistered_worlds = self._relay.unregister_worlds(
            sorted(affected_uris),
            db_paths=[canon_db] if canon_db else (),
        )

        # Remove from society.json manifest
        worlds_map.pop(clean_id, None)
        mf["worlds"] = worlds_map
        self._save_manifest(mf)

        # Path-traversal-safe deletion of worlds/<instance_id>/
        removed_dir = False
        worlds_root = self.worlds_dir.resolve()
        candidate_dir = (self.worlds_dir / rec.instance_id).resolve()
        if candidate_dir.parent != worlds_root:
            raise GovernanceViolationError(
                f"非法世界目录路径，已拦截路径穿越：{rec.instance_id!r}",
                code="SOCIETY_PATH_TRAVERSAL_BLOCKED",
            )
        if candidate_dir.exists() and candidate_dir.is_dir():
            shutil.rmtree(candidate_dir)
            removed_dir = True

        return {
            "instance_id": rec.instance_id,
            "world_uri": rec.world_uri,
            "display_name": rec.display_name,
            "revoked_bindings": revoked_bindings,
            "revoked_count": len(revoked_bindings),
            "unregistered_worlds": unregistered_worlds,
            "removed_dir": removed_dir,
            "reason": clean_reason,
        }

    def register_observed_world(
        self,
        *,
        world_uri: str,
        ontology_name: str,
        display_name: str,
        runtime_module: str,
        db_path: str,
        default_role: str = "",
        default_actor_id: str = "",
        category: SubjectCategory = "enterprise",
    ) -> None:
        """Record any live world opened directly via ``open_session`` so the Society Workbench reflects it."""
        if not db_path or ":memory:" in db_path:
            return
        mf = self._load_manifest()
        worlds_map: dict[str, Any] = dict(mf.get("worlds") or {})
        clean_db = str(Path(db_path[len("sqlite:///") :] if db_path.startswith("sqlite:///") else db_path).resolve())
        for existing in worlds_map.values():
            if isinstance(existing, dict) and existing.get("db_path") == clean_db:
                return
        slug = _sanitize_slug(f"{ontology_name}_{hashlib.sha256(clean_db.encode()).hexdigest()[:6]}")
        now = _utc_now()
        rec = SocietyWorldRecord(
            instance_id=slug,
            world_uri=world_uri or make_world_uri(ontology_name, slug),
            display_name=display_name or ontology_name,
            category=category,
            ontology_name=ontology_name,
            ontology_ids=[],
            runtime_module=runtime_module,
            db_path=clean_db,
            default_role=default_role,
            default_actor_id=default_actor_id,
            created_at=now,
            updated_at=now,
        )
        worlds_map[slug] = rec.model_dump(mode="json")
        mf["worlds"] = worlds_map
        self._save_manifest(mf)

    def overview(self, *, include_paths: bool = False) -> dict[str, Any]:
        """Return strictly non-sensitive Virtual Society overview (ZERO private balances/ledgers)."""
        mf = self._load_manifest()
        manifest_worlds = {
            k: SocietyWorldRecord.model_validate(v)
            for k, v in (mf.get("worlds") or {}).items()
            if isinstance(v, dict)
        }
        relay_worlds = self._relay.list_worlds()
        bindings_raw = self._relay.list_bindings(include_revoked=True)

        # Read recent CRL revocations safely
        revocations: list[dict[str, Any]] = []
        try:
            with closing(sqlite3.connect(str(self.relay_path), timeout=5.0)) as conn:
                conn.row_factory = sqlite3.Row
                rows = conn.execute(
                    "SELECT revocation_id, binding_id, host_world_uri, bound_world_uri, slot_name, revoked_by, reason, revoked_at "
                    "FROM relay_revocations ORDER BY revoked_at DESC LIMIT 30"
                ).fetchall()
                revocations = [dict(r) for r in rows]
        except Exception:
            revocations = []

        # Count active bindings per host / bound URI (labels enriched after world maps are built)
        active_by_host: dict[str, int] = {}
        active_by_bound: dict[str, int] = {}
        for b in bindings_raw:
            if b.status == "active":
                active_by_host[b.host_world_uri] = active_by_host.get(b.host_world_uri, 0) + 1
                active_by_bound[b.bound_world_uri] = active_by_bound.get(b.bound_world_uri, 0) + 1

        individuals: list[dict[str, Any]] = []
        enterprises: list[dict[str, Any]] = []
        institutions: list[dict[str, Any]] = []
        individual_hosts: list[dict[str, Any]] = []

        seen_world_uris: set[str] = set()
        seen_db_paths: set[str] = set()
        relay_prov_by_uri = {
            str(rw.get("world_uri") or ""): (rw.get("provides") if isinstance(rw.get("provides"), dict) else {})
            for rw in relay_worlds
        }
        # 1. Include all manifest worlds
        for rec in manifest_worlds.values():
            seen_world_uris.add(rec.world_uri)
            if rec.db_path and ":memory:" not in rec.db_path:
                try:
                    seen_db_paths.add(str(Path(rec.db_path).expanduser().resolve()))
                except Exception:
                    seen_db_paths.add(rec.db_path)
            rprov = relay_prov_by_uri.get(rec.world_uri) or {}
            pub_roles_val = list(rec.public_roles) or [
                p for p in (rprov.get("public_roles") or ()) if isinstance(p, dict) and p.get("name")
            ]
            pub_svcs_val = list(rec.public_services) or [
                str(s) for s in (rprov.get("public_services") or ()) if isinstance(s, str)
            ]
            item: dict[str, Any] = {
                "instance_id": rec.instance_id,
                "world_uri": rec.world_uri,
                "display_name": rec.display_name,
                "category": rec.category,
                "ontology_name": rec.ontology_name,
                "ontology_ids": list(rec.ontology_ids),
                "default_role": rec.default_role,
                "default_actor_id": rec.default_actor_id,
                "roles": list(rec.roles),
                "public_roles": pub_roles_val,
                "public_services": pub_svcs_val,
                "unbound_requires": list(rec.unbound_requires),
                "active_bindings_count": active_by_host.get(rec.world_uri, 0),
                "created_at": rec.created_at,
            }
            if include_paths:
                item["runtime_module"] = rec.runtime_module
                item["db_path"] = rec.db_path
            if rec.category == "individual":
                individual_hosts.append(item)
            elif rec.category == "institution":
                institutions.append(item)
            else:
                enterprises.append(item)

        # 2. Discover pooled individuals & externally registered worlds from relay_worlds (strictly public_profile only!)
        for rw in relay_worlds:
            wuri = str(rw.get("world_uri") or "")
            prov = rw.get("provides") if isinstance(rw.get("provides"), dict) else {}
            pub_prof = prov.get("public_profile")
            if isinstance(pub_prof, dict):
                # Pooled logical individual (ZERO private deposit/equity/loan fields!)
                safe_prof = {
                    k: v
                    for k, v in pub_prof.items()
                    if not any(tok in str(k).lower() for tok in ("deposit", "balance", "cash", "equity", "loan", "worth", "salary", "wage"))
                }
                individuals.append(
                    {
                        "world_uri": wuri,
                        "instance_id": str(rw.get("instance_id") or ""),
                        "display_name": str(rw.get("display_name") or safe_prof.get("full_name") or wuri),
                        "ontology_name": str(rw.get("ontology_name") or ""),
                        "profile": safe_prof,
                        "status": str(safe_prof.get("status") or "active"),
                        "subject_role": str(prov.get("subject_role") or ""),
                        "subject_actor_id": str(prov.get("subject_actor_id") or ""),
                        "public_roles": [
                            p for p in (prov.get("public_roles") or ()) if isinstance(p, dict) and p.get("name")
                        ],
                        "active_bindings_count": active_by_bound.get(wuri, 0),
                        **({"runtime_module": rw.get("runtime_module", ""), "db_path": rw.get("db_path", "")} if include_paths else {}),
                    }
                )
                continue
            if wuri in seen_world_uris:
                continue
            raw_rw_db = str(rw.get("db_path") or "")
            canon_rw_db = raw_rw_db[len("sqlite:///") :] if raw_rw_db.startswith("sqlite:///") else raw_rw_db
            if canon_rw_db and ":memory:" not in canon_rw_db:
                try:
                    canon_rw_db = str(Path(canon_rw_db).expanduser().resolve())
                except Exception:
                    pass
                if canon_rw_db in seen_db_paths:
                    continue
                seen_db_paths.add(canon_rw_db)
            seen_world_uris.add(wuri)
            cat = str(prov.get("category") or "enterprise")
            raw_role_labels = prov.get("role_labels") if isinstance(prov.get("role_labels"), dict) else {}
            item_rw: dict[str, Any] = {
                "instance_id": str(prov.get("instance_id") or rw.get("instance_id") or "default"),
                "world_uri": wuri,
                "display_name": str(rw.get("display_name") or rw.get("ontology_name") or wuri),
                "category": cat,
                "ontology_name": str(rw.get("ontology_name") or ""),
                "ontology_ids": list(prov.get("ontology_ids") or ()),
                "default_role": (prov.get("roles") or [""])[0] if isinstance(prov.get("roles"), list) and prov.get("roles") else "",
                "default_actor_id": "",
                "roles": [
                    {"name": r, "label": str(raw_role_labels.get(r) or r)}
                    for r in (prov.get("roles") or ())
                    if isinstance(r, str)
                ],
                "public_roles": [
                    p for p in (prov.get("public_roles") or ()) if isinstance(p, dict) and p.get("name")
                ],
                "public_services": [
                    str(s) for s in (prov.get("public_services") or ()) if isinstance(s, str)
                ],
                "unbound_requires": list(prov.get("unbound_requires") or ()),
                "active_bindings_count": active_by_host.get(wuri, 0),
            }
            if include_paths:
                item_rw["runtime_module"] = str(rw.get("runtime_module") or "")
                item_rw["db_path"] = str(rw.get("db_path") or "")
            if cat == "individual":
                individual_hosts.append(item_rw)
            elif cat == "institution":
                institutions.append(item_rw)
            else:
                enterprises.append(item_rw)

        display_name_map: dict[str, str] = {}
        registered_uris: set[str] = set()
        world_role_labels: dict[tuple[str, str], str] = {}
        onto_role_labels: dict[tuple[str, str], str] = {}
        global_role_label_sets: dict[str, set[str]] = {}

        def _record_role_label(wuri: str, onto: str, rname: str, lbl: str) -> None:
            rn = str(rname or "").strip()
            rl = str(lbl or "").strip()
            if not rn or not rl or rl == rn:
                return
            if wuri:
                world_role_labels[(wuri, rn)] = rl
            if onto:
                onto_role_labels.setdefault((onto, rn), rl)
            global_role_label_sets.setdefault(rn, set()).add(rl)

        for grp in (individual_hosts, individuals, enterprises, institutions):
            for entry in grp:
                u = str(entry.get("world_uri") or "").strip()
                dn = str(entry.get("display_name") or "").strip()
                onto = str(entry.get("ontology_name") or "").strip()
                if u:
                    registered_uris.add(u)
                    if dn and dn != u:
                        display_name_map[u] = dn
                for r in entry.get("roles") or ():
                    if isinstance(r, dict):
                        _record_role_label(u, onto, r.get("name", ""), r.get("label", ""))
                for pr in entry.get("public_roles") or ():
                    if isinstance(pr, dict):
                        _record_role_label(u, onto, pr.get("name", ""), pr.get("label", ""))
        for rw in relay_worlds:
            u = str(rw.get("world_uri") or "").strip()
            dn = str(rw.get("display_name") or "").strip()
            onto = str(rw.get("ontology_name") or "").strip()
            if u:
                registered_uris.add(u)
                if dn and dn != u and u not in display_name_map:
                    display_name_map[u] = dn
            prov = rw.get("provides") if isinstance(rw.get("provides"), dict) else {}
            rlabels = prov.get("role_labels") if isinstance(prov.get("role_labels"), dict) else {}
            for rn, rl in rlabels.items():
                _record_role_label(u, onto, str(rn), str(rl))
            for pr in prov.get("public_roles") or ():
                if isinstance(pr, dict):
                    _record_role_label(u, onto, pr.get("name", ""), pr.get("label", ""))
        for b in bindings_raw:
            if b.bound_world_uri and b.bound_display_name and b.bound_display_name != b.bound_world_uri and b.bound_world_uri not in display_name_map:
                display_name_map[b.bound_world_uri] = b.bound_display_name

        # Backfill relay-only worlds whose provides lacked role_labels when another world of the same ontology has them
        for grp in (individual_hosts, enterprises, institutions):
            for entry in grp:
                u = str(entry.get("world_uri") or "").strip()
                onto = str(entry.get("ontology_name") or "").strip()
                for r in entry.get("roles") or ():
                    if isinstance(r, dict) and r.get("name") and (not r.get("label") or r.get("label") == r.get("name")):
                        rn = str(r["name"])
                        resolved = (
                            world_role_labels.get((u, rn))
                            or onto_role_labels.get((onto, rn))
                            or (next(iter(global_role_label_sets[rn])) if len(global_role_label_sets.get(rn, ())) == 1 else "")
                        )
                        if resolved:
                            r["label"] = resolved

        def _resolve_slot_label(host_uri: str, slot_name: str) -> str:
            sn = str(slot_name or "").strip()
            if not sn:
                return ""
            if (host_uri, sn) in world_role_labels:
                return world_role_labels[(host_uri, sn)]
            onto = ""
            if host_uri.startswith("world://"):
                tail = host_uri[len("world://") :]
                if "/" in tail:
                    onto = tail.split("/", 1)[0]
            if onto and (onto, sn) in onto_role_labels:
                return onto_role_labels[(onto, sn)]
            cands = global_role_label_sets.get(sn)
            if cands and len(cands) == 1:
                return next(iter(cands))
            return ""

        bindings_out: list[dict[str, Any]] = []
        for b in bindings_raw:
            d = b.model_dump(mode="json")
            d["direction"] = "inward" if b.slot_kind in ("role", "organ") else "requires"
            d["host_display_name"] = display_name_map.get(b.host_world_uri, "")
            d["bound_display_name"] = (
                b.bound_display_name
                if (b.bound_display_name and b.bound_display_name != b.bound_world_uri)
                else display_name_map.get(b.bound_world_uri, "")
            )
            d["host_registered"] = b.host_world_uri in registered_uris
            d["bound_registered"] = b.bound_world_uri in registered_uris
            d["slot_label"] = _resolve_slot_label(b.host_world_uri, b.slot_name)
            bindings_out.append(d)

        for rv in revocations:
            hu = str(rv.get("host_world_uri") or "")
            bu = str(rv.get("bound_world_uri") or "")
            rb = str(rv.get("revoked_by") or "")
            sn = str(rv.get("slot_name") or "")
            rv["host_display_name"] = display_name_map.get(hu, "")
            rv["bound_display_name"] = display_name_map.get(bu, "")
            rv["revoked_by_display_name"] = display_name_map.get(rb, "")
            rv["host_registered"] = hu in registered_uris
            rv["bound_registered"] = bu in registered_uris
            rv["slot_label"] = _resolve_slot_label(hu, sn)

        try:
            clearing_data = self._relay.summarize_messages(limit=20, display_names=display_name_map)
            clearing_summary = clearing_data["summary"]
            clearing_flows = clearing_data["flows"]
        except Exception:
            clearing_summary = {
                "total_messages": 0,
                "delivered_count": 0,
                "in_transit_count": 0,
                "rejected_count": 0,
                "settled_clearing_count": 0,
                "settled_clearing_volume": "0.00",
                "in_transit_clearing_volume": "0.00",
            }
            clearing_flows = []

        active_bindings_cnt = sum(1 for b in bindings_out if b.get("status") == "active")
        pending_bindings_cnt = sum(1 for b in bindings_out if b.get("status") == "pending")
        settled_vol = Decimal(str(clearing_summary.get("settled_clearing_volume") or "0.00"))
        in_transit_vol = Decimal(str(clearing_summary.get("in_transit_clearing_volume") or "0.00"))
        delivered_cnt = int(clearing_summary.get("delivered_count") or 0)
        in_transit_cnt = int(clearing_summary.get("in_transit_count") or 0)
        rejected_cnt = int(clearing_summary.get("rejected_count") or 0)
        settled_cnt = int(clearing_summary.get("settled_clearing_count") or 0)
        total_subjects = len(enterprises) + len(institutions) + len(individuals)
        macro_kpis = [
            {
                "label": "社会主体总数",
                "value": str(total_subjects),
                "formatted_value": f"{total_subjects} 个",
                "subtitle": f"{len(enterprises)} 企业 · {len(individuals)} 自然人 · {len(institutions)} 机构",
                "kind": "number",
                "alert": False,
            },
            {
                "label": "活跃跨世界绑定",
                "value": str(active_bindings_cnt),
                "formatted_value": f"{active_bindings_cnt} 条",
                "subtitle": f"{pending_bindings_cnt} 待确认 · {len(revocations)} 次权威吊销",
                "kind": "number",
                "alert": pending_bindings_cnt > 0,
            },
            {
                "label": "跨世界已清算总额",
                "value": f"{settled_vol:.2f}",
                "formatted_value": f"¥{settled_vol:,.2f}",
                "subtitle": f"{settled_cnt} 笔资金 · 共 {delivered_cnt} 笔已达",
                "kind": "money",
                "alert": False,
            },
            {
                "label": "在途清算金额",
                "value": f"{in_transit_vol:.2f}",
                "formatted_value": f"¥{in_transit_vol:,.2f}",
                "subtitle": (
                    f"{in_transit_cnt} 笔在途 · {rejected_cnt} 笔拒收退回"
                    if (in_transit_cnt > 0 or rejected_cnt > 0)
                    else "0 笔在途 · 清算零滞留"
                ),
                "kind": "money",
                "alert": in_transit_cnt > 0,
            },
        ]

        try:
            negotiation_threads = self._relay.list_counter_threads(limit=20, display_names=display_name_map)
        except Exception:
            negotiation_threads = []

        return {
            "society_id": str(mf.get("society_id") or "default"),
            "name": str(mf.get("name") or "默认虚拟社会"),
            "individual_hosts": individual_hosts,
            "individuals": individuals,
            "enterprises": enterprises,
            "institutions": institutions,
            "bindings": bindings_out,
            "revocations": revocations,
            "clearing_summary": clearing_summary,
            "clearing_flows": clearing_flows,
            "negotiation_threads": negotiation_threads,
            "macro_kpis": macro_kpis,
            "counts": {
                "individuals": len(individuals),
                "individual_hosts": len(individual_hosts),
                "enterprises": len(enterprises),
                "institutions": len(institutions),
                "active_bindings": active_bindings_cnt,
            },
        }


__all__ = [
    "OntologyRegistry",
    "RegistryEntry",
    "SOCIETY_DIR_ENV",
    "SocietyWorldRecord",
    "SubjectCategory",
    "WorldSociety",
    "build_society_world_runtime",
    "resolve_default_society_dir",
]
