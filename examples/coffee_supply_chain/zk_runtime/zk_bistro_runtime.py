"""第二步 · 异构下游街角精品咖啡小馆运行态（PSM — 仅连公共银行制度锚点，零跨企业标准贸易接口）。"""

from __future__ import annotations

from pathlib import Path

from openontology import Actor, WorldRef, make_world_uri
from openontology.runtime import OntologyRuntime, SQLiteFederationRelay

from ..domain.protocol import BankClearingContract
from ..runtime._relay_utils import resolve_sc_relay_path
from ..runtime.roastery_runtime import make_bank_clearing_adapter
from ..zk_domain.zk_bistro_domain import BistroBuyerRole, zk_corner_bistro

ZK_CAFE_BANK_ACCOUNT = "ACCT-ZK-CAFE"


def build_runtime(
    brain_db_url: str = "sqlite:///:memory:",
    *,
    db_url: str | None = None,
    adapter_state_dir: str | Path | None = None,
    relay_db_path: str | Path | None = None,
    instance_id: str = "default",
    display_name: str = "",
    world_uri: str = "",
    autonomous_roles: bool = False,
) -> OntologyRuntime:
    """装配第二步异构下游街角精品咖啡小馆运行态。"""
    eff_inst = str(instance_id or "default").strip() or "default"
    eff_uri = str(world_uri or "").strip() or make_world_uri(zk_corner_bistro.name, eff_inst)
    rt = OntologyRuntime(
        zk_corner_bistro,
        db_url=db_url or brain_db_url,
        auto_dispatch=True,
        world_uri=eff_uri,
    )
    if autonomous_roles:
        rt.bind_role(BistroBuyerRole)
    else:
        rt.bind_human_role(BistroBuyerRole)

    admin = Actor(actor_id="system:bootstrap", role="admin")
    if rt.actors.get("human:bistro_buyer") is None:
        rt.actors.register(
            display_name="小馆寻源采购专员",
            actor_id="human:bistro_buyer",
            target_name="BistroBuyerRole",
            target_kind="role",
            rls_tags={},
            by_actor=admin,
        )

    rel_path = resolve_sc_relay_path(relay_db_path=relay_db_path, adapter_state_dir=adapter_state_dir)
    relay = SQLiteFederationRelay(rel_path) if rel_path is not None else None
    rt.bind(BankClearingContract, make_bank_clearing_adapter(rt, relay))

    if relay is not None:
        relay.register_world(
            WorldRef(
                world_uri=rt.world_uri,
                display_name=display_name or "街角精品咖啡小馆（零知识）",
                kind="ontology",
            ),
            runtime_module="examples.coffee_supply_chain.zk_runtime.zk_bistro_runtime",
            db_path=rt.db_url,
            provides={
                "category": "enterprise",
                "instance_id": eff_inst,
                "roles": ["BistroBuyerRole"],
                "services": ["BistroProcurementService"],
            },
        )
    rt._federation_relay = relay  # type: ignore[attr-defined]
    rt._world_display_name = display_name or "街角精品咖啡小馆（零知识）"  # type: ignore[attr-defined]
    return rt


__all__ = ["ZK_CAFE_BANK_ACCOUNT", "build_runtime"]
