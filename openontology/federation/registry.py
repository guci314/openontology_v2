"""Versioned Cross-Industry Protocol Pack Registry & Breaking-Change Compatibility Gate (RFC-0006 Phase 3).

Provides:
* ``SemVer``                    -- Strict semantic version parser and ordering comparator.
* ``check_protocol_evolution``  -- Deterministic breaking-change detector between two versions
  of a ``ProtocolPackSpec`` (minor/patch bumps MUST be strictly additive; breaking changes
  require a major version increment).
* ``ProtocolPackRegistry``      -- Discoverable registry of standard horizontal Protocol Packs
  (for ``oo-distill`` Stage 0 reuse and ecosystem-wide provider/consumer conformance sweeps).
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass
from typing import Any, Literal, Mapping, Sequence

from pydantic import BaseModel, ConfigDict

from ..dsl import AgentInterface, Ontology, ServiceInterface
from .contracts import ProtocolConformanceReport, ProtocolPackSpec, verify_protocol_conformance


@dataclass(frozen=True, order=True)
class SemVer:
    """Strict ``MAJOR.MINOR.PATCH`` semantic version."""

    major: int
    minor: int
    patch: int

    @classmethod
    def parse(cls, raw: str) -> "SemVer":
        parts = str(raw or "").strip().split(".")
        if len(parts) != 3:
            raise ValueError(f"Invalid SemVer string (expected MAJOR.MINOR.PATCH): {raw!r}")
        try:
            nums = tuple(int(p) for p in parts)
        except ValueError as exc:
            raise ValueError(f"Invalid SemVer integer component in {raw!r}") from exc
        if any(n < 0 for n in nums):
            raise ValueError(f"SemVer components must be non-negative: {raw!r}")
        return cls(nums[0], nums[1], nums[2])

    def __str__(self) -> str:
        return f"{self.major}.{self.minor}.{self.patch}"


class ProtocolCompatibilityReport(BaseModel):
    """Deterministic compatibility verdict comparing two versions of a ``ProtocolPackSpec``."""

    model_config = ConfigDict(frozen=True)

    protocol_id: str
    old_version: str
    new_version: str
    compatible: bool
    requires_major_bump: bool
    breaking_changes: tuple[str, ...] = ()
    additive_changes: tuple[str, ...] = ()


def _extract_iface_param_map(iface: type[ServiceInterface]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for attr_name, raw_fn in inspect.getmembers(iface, predicate=inspect.isfunction):
        if attr_name.startswith("_"):
            continue
        op_meta = getattr(raw_fn, "__oo_op_meta__", None)
        wh_meta = getattr(raw_fn, "__oo_webhook_meta__", None)
        is_ro_attr = bool(getattr(raw_fn, "__oo_readonly__", False))
        if op_meta is None and wh_meta is None and not is_ro_attr:
            continue
        is_wh = bool(wh_meta is not None or (isinstance(op_meta, dict) and op_meta.get("is_webhook")))
        is_ro = bool(is_ro_attr or (isinstance(op_meta, dict) and op_meta.get("readonly")))
        sig = inspect.signature(raw_fn)
        req_params: set[str] = set()
        all_params: set[str] = set()
        for p in sig.parameters.values():
            if p.name in ("self", "tx", "ctx", "actor"):
                continue
            if p.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
                continue
            all_params.add(p.name)
            if p.default is inspect.Parameter.empty:
                req_params.add(p.name)
        out[attr_name] = {
            "readonly": is_ro,
            "is_webhook": is_wh,
            "required": req_params,
            "accepted": all_params,
        }
    return out


def check_protocol_evolution(
    old_pack: ProtocolPackSpec,
    new_pack: ProtocolPackSpec,
) -> ProtocolCompatibilityReport:
    """Deterministically compare ``old_pack`` -> ``new_pack`` for breaking vs additive changes."""
    if old_pack.protocol_id != new_pack.protocol_id:
        raise ValueError(
            f"Cannot compare distinct protocol_ids: {old_pack.protocol_id!r} vs {new_pack.protocol_id!r}"
        )
    old_v = SemVer.parse(old_pack.version)
    new_v = SemVer.parse(new_pack.version)

    breaking: list[str] = []
    additive: list[str] = []

    if new_v <= old_v:
        breaking.append(f"Version did not monotonically increase: {old_v} -> {new_v}")

    old_svcs = {cls.__name__: _extract_iface_param_map(cls) for cls in old_pack.service_interfaces}
    new_svcs = {cls.__name__: _extract_iface_param_map(cls) for cls in new_pack.service_interfaces}

    for sname, old_ops in old_svcs.items():
        if sname not in new_svcs:
            breaking.append(f"Removed ServiceInterface {sname!r}")
            continue
        new_ops = new_svcs[sname]
        for op_name, ometa in old_ops.items():
            if op_name not in new_ops:
                breaking.append(f"Removed operation {sname}.{op_name}")
                continue
            nmeta = new_ops[op_name]
            if ometa["readonly"] != nmeta["readonly"]:
                breaking.append(
                    f"Changed readonly flag on {sname}.{op_name}: {ometa['readonly']} -> {nmeta['readonly']}"
                )
            if ometa["is_webhook"] != nmeta["is_webhook"]:
                breaking.append(
                    f"Changed webhook flag on {sname}.{op_name}: {ometa['is_webhook']} -> {nmeta['is_webhook']}"
                )
            new_required = sorted(nmeta["required"] - ometa["required"])
            if new_required:
                breaking.append(f"Added required parameter(s) {new_required} to {sname}.{op_name}")
            removed_params = sorted(ometa["accepted"] - nmeta["accepted"])
            if removed_params:
                breaking.append(f"Removed accepted parameter(s) {removed_params} from {sname}.{op_name}")
            new_optional = sorted((nmeta["accepted"] - ometa["accepted"]) - nmeta["required"])
            if new_optional:
                additive.append(f"Added optional parameter(s) {new_optional} to {sname}.{op_name}")
        for op_name in sorted(set(new_ops) - set(old_ops)):
            additive.append(f"Added operation {sname}.{op_name}")

    for sname in sorted(set(new_svcs) - set(old_svcs)):
        additive.append(f"Added ServiceInterface {sname!r}")

    old_agents = old_pack.required_agent_skills()
    new_agents = new_pack.required_agent_skills()
    for aname, oskills in old_agents.items():
        if aname not in new_agents:
            breaking.append(f"Removed AgentInterface {aname!r}")
            continue
        nskill_set = set(new_agents[aname])
        oskill_set = set(oskills)
        for sk in sorted(oskill_set - nskill_set):
            breaking.append(f"Removed skill {aname}.{sk}")
        for sk in sorted(nskill_set - oskill_set):
            additive.append(f"Added skill {aname}.{sk}")
    for aname in sorted(set(new_agents) - set(old_agents)):
        additive.append(f"Added AgentInterface {aname!r}")

    has_contract_break = any(not b.startswith("Version did not monotonically") for b in breaking)
    version_ok = new_v > old_v
    major_bumped = new_v.major > old_v.major
    compatible = version_ok and ((not has_contract_break) or major_bumped)

    return ProtocolCompatibilityReport(
        protocol_id=new_pack.protocol_id,
        old_version=str(old_v),
        new_version=str(new_v),
        compatible=compatible,
        requires_major_bump=has_contract_break,
        breaking_changes=tuple(breaking),
        additive_changes=tuple(additive),
    )


@dataclass(frozen=True)
class RegistryEntry:
    """Stored metadata wrapper for a registered ``ProtocolPackSpec`` version."""

    pack: ProtocolPackSpec
    semver: SemVer
    tags: tuple[str, ...] = ()
    stability: Literal["draft", "stable", "deprecated"] = "stable"


class ProtocolPackRegistry:
    """Versioned registry of reusable horizontal Protocol Packs with compatibility enforcement."""

    def __init__(self) -> None:
        self._entries: dict[str, dict[str, RegistryEntry]] = {}

    def register(
        self,
        pack: ProtocolPackSpec,
        *,
        tags: Sequence[str] = (),
        stability: Literal["draft", "stable", "deprecated"] = "stable",
        enforce_compatibility: bool = True,
    ) -> ProtocolCompatibilityReport | None:
        """Register a versioned ``ProtocolPackSpec``, optionally gating against breaking minor bumps."""
        sv = SemVer.parse(pack.version)
        bucket = self._entries.setdefault(pack.protocol_id, {})
        if str(sv) in bucket:
            raise ValueError(f"Protocol pack {pack.protocol_id}@{sv} is already registered")

        compat_report: ProtocolCompatibilityReport | None = None
        if bucket:
            latest_entry = max(bucket.values(), key=lambda e: e.semver)
            compat_report = check_protocol_evolution(latest_entry.pack, pack)
            if enforce_compatibility and not compat_report.compatible:
                raise ValueError(
                    f"Breaking protocol evolution rejected for {pack.protocol_id} "
                    f"{latest_entry.semver} -> {sv}: {list(compat_report.breaking_changes)}"
                )

        bucket[str(sv)] = RegistryEntry(
            pack=pack,
            semver=sv,
            tags=tuple(dict.fromkeys(str(t).strip().lower() for t in tags if str(t).strip())),
            stability=stability,
        )
        return compat_report

    def get(self, protocol_id: str, version: str | None = None) -> ProtocolPackSpec:
        """Return a specific version or the highest SemVer registered for ``protocol_id``."""
        bucket = self._entries.get(protocol_id)
        if not bucket:
            raise KeyError(f"Unknown protocol pack {protocol_id!r}")
        if version is not None:
            sv = str(SemVer.parse(version))
            if sv not in bucket:
                raise KeyError(f"Unknown version {sv!r} for protocol pack {protocol_id!r}")
            return bucket[sv].pack
        non_dep = [e for e in bucket.values() if e.stability != "deprecated"]
        chosen = max(non_dep or list(bucket.values()), key=lambda e: e.semver)
        return chosen.pack

    def list_packs(
        self,
        *,
        tag: str | None = None,
        include_deprecated: bool = False,
        latest_only: bool = True,
    ) -> list[ProtocolPackSpec]:
        """List registered protocol packs, optionally filtered by tag."""
        want_tag = tag.strip().lower() if tag else None
        out: list[ProtocolPackSpec] = []
        for pid in sorted(self._entries):
            entries = [
                e
                for e in self._entries[pid].values()
                if (include_deprecated or e.stability != "deprecated")
                and (want_tag is None or want_tag in e.tags)
            ]
            if not entries:
                continue
            if latest_only:
                out.append(max(entries, key=lambda e: e.semver).pack)
            else:
                out.extend(e.pack for e in sorted(entries, key=lambda e: e.semver))
        return out

    def find_by_interface(
        self,
        interface_ref: type[ServiceInterface] | type[AgentInterface] | str,
    ) -> list[ProtocolPackSpec]:
        """Discover standard packs containing the given interface class or name."""
        name = interface_ref.__name__ if isinstance(interface_ref, type) else str(interface_ref)
        matches: list[ProtocolPackSpec] = []
        for pack in self.list_packs(latest_only=True):
            svc_names = {c.__name__ for c in pack.service_interfaces}
            agt_names = {c.__name__ for c in pack.agent_interfaces}
            if name in svc_names or name in agt_names:
                matches.append(pack)
        return matches

    def verify_ecosystem(
        self,
        protocol_id: str,
        *,
        version: str | None = None,
        providers: Sequence[Ontology] = (),
        consumers: Sequence[Ontology] = (),
    ) -> dict[str, ProtocolConformanceReport]:
        """Sweep all registered downstream provider/consumer ontologies against a pack version."""
        pack = self.get(protocol_id, version=version)
        reports: dict[str, ProtocolConformanceReport] = {}
        for onto in providers:
            reports[f"provider:{onto.name}"] = verify_protocol_conformance(onto, pack, role="provider")
        for onto in consumers:
            reports[f"consumer:{onto.name}"] = verify_protocol_conformance(onto, pack, role="consumer")
        return reports


__all__ = [
    "SemVer",
    "ProtocolCompatibilityReport",
    "RegistryEntry",
    "ProtocolPackRegistry",
    "check_protocol_evolution",
]
