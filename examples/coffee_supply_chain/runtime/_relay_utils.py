"""第一步供应链跨世界共享中继定位与投递辅助模块（纯 M1 运行态接线工具）。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable

from openontology.runtime import SQLiteFederationRelay


def resolve_sc_relay_path(
    *,
    relay_db_path: str | Path | None = None,
    adapter_state_dir: str | Path | None = None,
) -> Path | None:
    if relay_db_path:
        return Path(relay_db_path).expanduser().resolve()
    if os.environ.get("OO_FEDERATION_RELAY_MODE", "").strip() == "sandbox_intercept":
        return None
    env_p = os.environ.get("OO_FEDERATION_RELAY_DB", "").strip()
    if env_p:
        return Path(env_p).expanduser().resolve()
    if adapter_state_dir is not None:
        return Path(adapter_state_dir).expanduser().resolve() / "relay.sqlite3"
    return None


def find_persisted_world(relay: SQLiteFederationRelay, ontology_name: str) -> dict[str, Any] | None:
    """在共享中继中定位指定本体的首个持久化世界实例。"""
    cands = [
        w
        for w in relay.list_worlds(ontology_name=ontology_name)
        if str(w.get("db_path") or "").startswith("sqlite:///")
        and ":memory:" not in str(w.get("db_path") or "")
    ]
    return cands[0] if cands else None


def deliver_to_persisted_world(
    relay: SQLiteFederationRelay,
    ontology_name: str,
    builder: Callable[..., Any],
    inbox_processor: Callable[[Any, SQLiteFederationRelay], int],
) -> int:
    """若目标本体在共享中继中存在持久化实例，立即唤醒并排空其收件箱。"""
    chosen = find_persisted_world(relay, ontology_name)
    if chosen is None:
        return 0
    prov = chosen.get("provides") if isinstance(chosen.get("provides"), dict) else {}
    inst_id = str(prov.get("instance_id") or chosen.get("instance_id") or "default")
    rt = builder(
        db_url=str(chosen["db_path"]),
        relay_db_path=relay.db_path,
        instance_id=inst_id,
        display_name=str(chosen.get("display_name") or ""),
        world_uri=str(chosen.get("world_uri") or ""),
    )
    try:
        return inbox_processor(rt, relay)
    finally:
        rt.close()
