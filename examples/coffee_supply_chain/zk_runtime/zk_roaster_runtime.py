"""第二步 · 异构中游匠心精品烘焙工坊运行态（PSM — 自然语言销售柜台 + 银行托管纵深验真）。"""

from __future__ import annotations

from pathlib import Path

from openontology import Actor, WorldRef, make_world_uri
from openontology.runtime import OntologyRuntime, SQLiteFederationRelay, set_counter_default_mode

from ..domain.protocol import BankClearingContract, EscrowVerifyContract
from ..runtime._relay_utils import resolve_sc_relay_path
from ..runtime.roastery_runtime import make_bank_clearing_adapter
from ..zk_domain.zk_roaster_domain import (
    ArtisanInternalService,
    ArtisanMasterRole,
    RoasterCounterRole,
    zk_artisan_roaster,
)
from .zk_estate_runtime import make_escrow_verify_adapter

ZK_ROASTERY_BANK_ACCOUNT = "ACCT-ZK-ROAST"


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
    """装配第二步异构中游匠心烘焙工坊运行态。"""
    eff_inst = str(instance_id or "default").strip() or "default"
    eff_uri = str(world_uri or "").strip() or make_world_uri(zk_artisan_roaster.name, eff_inst)
    rt = OntologyRuntime(
        zk_artisan_roaster,
        db_url=db_url or brain_db_url,
        auto_dispatch=True,
        world_uri=eff_uri,
    )
    if autonomous_roles:
        rt.bind_role(ArtisanMasterRole)
    else:
        rt.bind_human_role(ArtisanMasterRole)
    rt.bind_human_role(RoasterCounterRole)
    set_counter_default_mode(rt, RoasterCounterRole, "ai")

    admin = Actor(actor_id="system:bootstrap", role="admin")
    if rt.actors.get("human:artisan_master") is None:
        rt.actors.register(
            display_name="匠心烘焙主理人",
            actor_id="human:artisan_master",
            target_name="ArtisanMasterRole",
            target_kind="role",
            rls_tags={},
            by_actor=admin,
        )

    rel_path = resolve_sc_relay_path(relay_db_path=relay_db_path, adapter_state_dir=adapter_state_dir)
    relay = SQLiteFederationRelay(rel_path) if rel_path is not None else None
    rt.bind(BankClearingContract, make_bank_clearing_adapter(rt, relay))
    rt.bind(
        EscrowVerifyContract,
        make_escrow_verify_adapter(
            rt,
            relay,
            void_service_cls=ArtisanInternalService,
            void_op_name="cancel_counter_sale",
            void_pk_param="order_no",
        ),
    )

    if relay is not None:
        relay.register_world(
            WorldRef(
                world_uri=rt.world_uri,
                display_name=display_name or "匠心精品烘焙工坊（零知识）",
                kind="ontology",
            ),
            runtime_module="examples.coffee_supply_chain.zk_runtime.zk_roaster_runtime",
            db_path=rt.db_url,
            provides={
                "category": "enterprise",
                "instance_id": eff_inst,
                "roles": ["ArtisanMasterRole", "RoasterCounterRole"],
                "services": ["ArtisanInternalService", "ArtisanPublicCounterService"],
                "public_services": ["ArtisanPublicCounterService"],
                "public_roles": [{"name": "RoasterCounterRole", "label": "烘焙工坊自然语言销售柜台"}],
            },
        )
    rt._federation_relay = relay  # type: ignore[attr-defined]
    rt._world_display_name = display_name or "匠心精品烘焙工坊（零知识）"  # type: ignore[attr-defined]
    return rt


__all__ = ["ZK_ROASTERY_BANK_ACCOUNT", "build_runtime"]
