"""Cross-Industry Protocol Pack specifications and static Gate-6 conformance verification.

Protocol Packs live independently of any industry ontology: they carry only pure
``Value`` DTOs, ``ServiceInterface`` (OpenAPI 3.1 + ``@webhook``) contracts, and
``AgentInterface`` (A2A skills) contracts — zero ``Entity`` classes, zero private state.
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass
from typing import Any, Literal, get_args, get_origin

from pydantic import BaseModel, ConfigDict

from ..dsl import AgentInterface, Entity, Ontology, ServiceInterface, ServiceSpec


@dataclass(frozen=True)
class ProtocolPackSpec:
    """Declarative specification of a versioned horizontal cross-industry Protocol Pack.

    Classified cleanly into two orthogonal families (per ``docs/principles/integration_principles.md``):
    * ``family="rea_exchange"`` -- Strongly-typed profiles of the REA value-exchange suite
      (commitment, physical custody event, monetary clearing event, labor, statutory fiscal).
    * ``family="general"``      -- Non-value-exchange collaborative protocols (identity/standing
      attestation, lazy bilateral entity alignment, custom domain coordination).
    """

    protocol_id: str
    version: str = "1.0.0"
    description: str = ""
    service_interfaces: tuple[type[ServiceInterface], ...] = ()
    agent_interfaces: tuple[type[AgentInterface], ...] = ()
    family: Literal["rea_exchange", "general"] = "general"
    rea_aspect: str = ""

    def required_service_ops(self) -> dict[str, dict[str, dict[str, Any]]]:
        """Extract declared ``@op`` and ``@webhook`` signatures per ``ServiceInterface``."""
        out: dict[str, dict[str, dict[str, Any]]] = {}
        for iface in self.service_interfaces:
            ops: dict[str, dict[str, Any]] = {}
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
                req_params = tuple(
                    p.name
                    for p in sig.parameters.values()
                    if p.name not in ("self", "tx", "ctx", "actor") and p.default is inspect.Parameter.empty
                )
                ops[attr_name] = {
                    "readonly": is_ro,
                    "is_webhook": is_wh,
                    "required_params": req_params,
                }
            out[iface.__name__] = ops
        return out

    def required_agent_skills(self) -> dict[str, tuple[str, ...]]:
        """Extract declared ``@skill`` names per ``AgentInterface``."""
        out: dict[str, tuple[str, ...]] = {}
        for aiface in self.agent_interfaces:
            skills: list[str] = []
            for attr_name, raw_fn in inspect.getmembers(aiface, predicate=inspect.isfunction):
                if attr_name.startswith("_"):
                    continue
                sk_meta = getattr(raw_fn, "__oo_skill_meta__", None)
                if sk_meta is not None or getattr(raw_fn, "__oo_skill__", False):
                    skills.append(str(sk_meta.get("name") or attr_name) if isinstance(sk_meta, dict) else attr_name)
            out[aiface.__name__] = tuple(sorted(skills))
        return out


class ProtocolConformanceReport(BaseModel):
    """Deterministic static verification outcome for an ontology against a ``ProtocolPackSpec``."""

    model_config = ConfigDict(frozen=True)

    protocol_id: str
    version: str
    ontology_name: str
    role: Literal["provider", "consumer"]
    ok: bool
    violations: tuple[str, ...] = ()
    matched_services: tuple[str, ...] = ()
    matched_roles: tuple[str, ...] = ()
    openapi_path_count: int = 0
    agent_card_count: int = 0


def _contains_forbidden_boundary_type(tp: Any) -> str | None:
    """Detect ``Entity`` subclasses or ``Ref[...]`` leaking through a public contract signature."""
    if tp is None or tp is Any:
        return None
    if isinstance(tp, type) and issubclass(tp, Entity):
        return f"Entity subclass {tp.__name__!r}"
    origin = get_origin(tp)
    if origin is not None:
        for arg in get_args(tp):
            if hasattr(arg, "target") and type(arg).__name__ == "_RefMeta":
                return f"Ref[{getattr(arg, 'target', '?')}]"
            nested = _contains_forbidden_boundary_type(arg)
            if nested:
                return nested
    return None


def _service_implements_interface(svc_spec: ServiceSpec, iface: type[ServiceInterface]) -> bool:
    if iface in (svc_spec.implements or ()):
        return True
    if svc_spec.cls is not None and issubclass(svc_spec.cls, iface):
        return True
    return any(
        (imp if isinstance(imp, str) else getattr(imp, "__name__", "")) == iface.__name__
        for imp in (svc_spec.implements or ())
    )


def verify_protocol_conformance(
    onto: Ontology,
    pack: ProtocolPackSpec,
    *,
    role: Literal["provider", "consumer"] = "provider",
) -> ProtocolConformanceReport:
    """Statically verify that ``onto`` conforms to ``pack`` as a Provider or Consumer.

    Checks:
    * Provider: public ``Service`` / ``Role`` coverage of every required op, webhook, and skill,
      parameter compatibility, and strict Gate-6 zero-Entity / zero-Ref boundary purity.
    * Consumer: explicit ``onto.use(...)`` registration of every required outbound interface.
    """
    violations: list[str] = []
    matched_services: list[str] = []
    matched_roles: list[str] = []

    if role == "consumer":
        for iface in pack.service_interfaces:
            if iface.__name__ not in onto.service_interfaces:
                violations.append(
                    f"Consumer ontology {onto.name!r} missing onto.use({iface.__name__}) for {pack.protocol_id}@{pack.version}"
                )
        for aiface in pack.agent_interfaces:
            if aiface.__name__ not in onto.agent_interfaces:
                violations.append(
                    f"Consumer ontology {onto.name!r} missing onto.use({aiface.__name__}) for {pack.protocol_id}@{pack.version}"
                )
        return ProtocolConformanceReport(
            protocol_id=pack.protocol_id,
            version=pack.version,
            ontology_name=onto.name,
            role="consumer",
            ok=not violations,
            violations=tuple(violations),
        )

    # Provider verification
    req_service_ops = pack.required_service_ops()
    public_svcs = list(onto.public_services.values())
    for iface in pack.service_interfaces:
        iname = iface.__name__
        implementers = [s for s in public_svcs if _service_implements_interface(s, iface)]
        if not implementers:
            violations.append(
                f"Provider ontology {onto.name!r} has no public Service implementing {iname} ({pack.protocol_id}@{pack.version})"
            )
            continue
        svc = implementers[0]
        matched_services.append(svc.name)
        for op_name, meta in req_service_ops.get(iname, {}).items():
            op_spec = svc.operations.get(op_name)
            if op_spec is None:
                violations.append(f"Service {svc.name!r} missing required operation {op_name!r} from {iname}")
                continue
            if not op_spec.public:
                violations.append(f"Operation {svc.name}.{op_name} is not exposed as public")
            if bool(op_spec.readonly) != bool(meta["readonly"]):
                violations.append(
                    f"Operation {svc.name}.{op_name} readonly mismatch: expected {meta['readonly']}, got {op_spec.readonly}"
                )
            if bool(op_spec.is_webhook) != bool(meta["is_webhook"]):
                violations.append(
                    f"Operation {svc.name}.{op_name} webhook mismatch: expected {meta['is_webhook']}, got {op_spec.is_webhook}"
                )
            # Check required parameters accepted by provider
            if op_spec.fn is not None:
                sig = inspect.signature(op_spec.fn)
                accepted = set(sig.parameters.keys())
                has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
                if not has_varkw:
                    for req_p in meta["required_params"]:
                        if req_p not in accepted:
                            violations.append(
                                f"Operation {svc.name}.{op_name} missing required parameter {req_p!r} from {iname}"
                            )
                # Gate-6 type leak check on annotations
                for pname, param in sig.parameters.items():
                    if pname in ("self", "tx", "ctx", "actor"):
                        continue
                    leak = _contains_forbidden_boundary_type(param.annotation)
                    if leak:
                        violations.append(f"Gate-6 leak in {svc.name}.{op_name} param {pname!r}: {leak}")
                ret_leak = _contains_forbidden_boundary_type(sig.return_annotation)
                if ret_leak:
                    violations.append(f"Gate-6 leak in {svc.name}.{op_name} return type: {ret_leak}")

    req_agent_skills = pack.required_agent_skills()
    public_roles = list(onto.public_roles.values())
    for aiface in pack.agent_interfaces:
        aname = aiface.__name__
        role_impls = [
            r
            for r in public_roles
            if aiface in (r.implements or ())
            or (r.cls is not None and issubclass(r.cls, aiface))
            or any(
                (imp if isinstance(imp, str) else getattr(imp, "__name__", "")) == aname
                for imp in (r.implements or ())
            )
        ]
        if not role_impls:
            violations.append(
                f"Provider ontology {onto.name!r} has no public Role implementing {aname} ({pack.protocol_id}@{pack.version})"
            )
            continue
        rspec = role_impls[0]
        matched_roles.append(rspec.name)
        exposed_skills = {sk.name for sk in rspec.contract_skills} | {sp.name for sp in rspec.sops}
        for sk_name in req_agent_skills.get(aname, ()):
            if sk_name not in exposed_skills:
                violations.append(f"Public Role {rspec.name!r} missing required skill {sk_name!r} from {aname}")

    openapi_docs = onto.export_public_openapi()
    path_count = sum(
        len(doc.get("paths", {})) for doc in openapi_docs.values() if isinstance(doc, dict)
    )
    agent_cards = onto.export_public_agent_cards()

    return ProtocolConformanceReport(
        protocol_id=pack.protocol_id,
        version=pack.version,
        ontology_name=onto.name,
        role="provider",
        ok=not violations,
        violations=tuple(violations),
        matched_services=tuple(matched_services),
        matched_roles=tuple(matched_roles),
        openapi_path_count=path_count,
        agent_card_count=len(agent_cards),
    )


__all__ = [
    "ProtocolPackSpec",
    "ProtocolConformanceReport",
    "verify_protocol_conformance",
]
