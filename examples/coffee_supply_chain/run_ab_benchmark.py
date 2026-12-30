"""多企业精品咖啡供应链双阶段 A/B 对照实验脚本（第一步标准契约 × 第二步真实 DeepSeek 零知识协作）。

可直接运行并输出精确的 6 维 A/B 对照指标，或传入 ``--mount-society-dir`` 将第二步零知识四世界
（公共清算银行 + 云雾高海拔庄园 + 匠心精品烘焙工坊 + 街角精品咖啡小馆）连同真实 DeepSeek
多轮洽谈实录与跨世界清算流水同步接入运行中的虚拟社会总控台（18770）。
"""

from __future__ import annotations

import argparse
from decimal import Decimal
import json
from pathlib import Path
from typing import Any

from openontology import Actor, make_world_uri
from openontology.runtime import SQLiteFederationRelay, WorldSociety, run_agent_to_counter_negotiation
from openontology.runtime.counter_chat import has_configured_counter_llm
from openontology.runtime.society import SocietyWorldRecord

from examples.coffee_supply_chain.domain.bank_domain import BankTreasuryService, sc_clearing_bank
from examples.coffee_supply_chain.runtime.bank_runtime import build_runtime as build_bank_runtime
from examples.coffee_supply_chain.runtime.step1_runner import run_step1_standard_supply_chain
from examples.coffee_supply_chain.zk_domain.zk_bistro_domain import (
    BistroNegotiatedDeal,
    BistroProcurementService,
    zk_corner_bistro,
)
from examples.coffee_supply_chain.zk_domain.zk_estate_domain import (
    EstateCrateOrder,
    EstateInternalService,
    zk_yunnan_estate,
)
from examples.coffee_supply_chain.zk_domain.zk_roaster_domain import (
    ArtisanCounterDeal,
    ArtisanInternalService,
    ArtisanRawBuyDeal,
    zk_artisan_roaster,
)
from examples.coffee_supply_chain.zk_runtime.step2_runner import run_step2_zero_knowledge_supply_chain
from examples.coffee_supply_chain.zk_runtime.zk_bistro_runtime import ZK_CAFE_BANK_ACCOUNT, build_runtime as build_bistro_runtime
from examples.coffee_supply_chain.zk_runtime.zk_estate_runtime import ZK_FARM_BANK_ACCOUNT, build_runtime as build_estate_runtime
from examples.coffee_supply_chain.zk_runtime.zk_roaster_runtime import ZK_ROASTERY_BANK_ACCOUNT, build_runtime as build_roaster_runtime


def _upsert_society_world_record(
    soc: WorldSociety,
    *,
    instance_id: str,
    world_uri: str,
    display_name: str,
    category: str,
    ontology_name: str,
    runtime_module: str,
    db_path: Path,
    default_role: str,
    default_actor_id: str,
    roles: list[dict[str, str]],
    public_roles: list[dict[str, str]],
    public_services: list[str],
) -> None:
    """将已持久化的主权世界写入虚拟社会清单（society.json），使工作台与洽谈接管一键可用。"""
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc).isoformat()
    mf = json.loads(soc.manifest_path.read_text(encoding="utf-8")) if soc.manifest_path.is_file() else {"worlds": {}}
    worlds_map = dict(mf.get("worlds") or {})
    rec = SocietyWorldRecord(
        instance_id=instance_id,
        world_uri=world_uri,
        display_name=display_name,
        category=category,  # type: ignore[arg-type]
        ontology_name=ontology_name,
        ontology_ids=[f"workspace:{ontology_name}"],
        runtime_module=runtime_module,
        db_path=str(db_path.resolve()),
        default_role=default_role,
        default_actor_id=default_actor_id,
        roles=roles,
        public_roles=public_roles,
        public_services=public_services,
        unbound_requires=[],
        created_at=now,
        updated_at=now,
    )
    worlds_map[instance_id] = rec.model_dump(mode="json")
    mf["worlds"] = worlds_map
    mf["updated_at"] = now
    tmp = soc.manifest_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(mf, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(soc.manifest_path)


def mount_zk_supply_chain_into_society(society_dir: str | Path, *, use_live_llm: bool = True) -> dict[str, Any]:
    """将第二步零知识四世界实例化进指定虚拟社会目录，并现场跑通两段真实 DeepSeek 洽谈与银行放款闭环。"""
    import shutil

    soc_path = Path(society_dir).expanduser().resolve()
    soc = WorldSociety(soc_path, workspace_root=Path(__file__).resolve().parents[2])
    relay = SQLiteFederationRelay(soc.relay_path)

    # 若之前已挂载则先安全删除重装以保证演示状态干净
    world_specs = [
        ("sc_bank", sc_clearing_bank.name, "供应链公共清算银行", "institution", "examples.coffee_supply_chain.runtime.bank_runtime", "ClearingOfficerRole", "human:clearing_officer", [{"name": "ClearingOfficerRole", "label": "清算专员"}], [{"name": "PublicVerifyRole", "label": "托管核验柜台"}], ["BankPublicVerifyService"]),
        ("zk_estate", zk_yunnan_estate.name, "云雾高海拔庄园（按箱20kg）", "enterprise", "examples.coffee_supply_chain.zk_runtime.zk_estate_runtime", "EstateOwnerRole", "human:estate_owner", [{"name": "EstateOwnerRole", "label": "庄园主"}], [{"name": "EstateSalesCounterRole", "label": "庄园自然语言销售柜台"}], ["EstateSalesCounterService"]),
        ("zk_roaster", zk_artisan_roaster.name, "匠心精品烘焙工坊（按公斤1kg）", "enterprise", "examples.coffee_supply_chain.zk_runtime.zk_roaster_runtime", "ArtisanMasterRole", "human:artisan_master", [{"name": "ArtisanMasterRole", "label": "烘焙主理人"}], [{"name": "RoasterCounterRole", "label": "烘焙工坊自然语言销售柜台"}], ["ArtisanPublicCounterService"]),
        ("zk_bistro", zk_corner_bistro.name, "街角精品咖啡小馆（按袋5kg）", "enterprise", "examples.coffee_supply_chain.zk_runtime.zk_bistro_runtime", "BistroBuyerRole", "human:bistro_buyer", [{"name": "BistroBuyerRole", "label": "寻源采购专员"}], [], []),
    ]
    for inst_id, onto_name, *_ in world_specs:
        if soc.get_world(inst_id) is not None:
            soc.delete_world(inst_id, reason="重跑供应链双阶段实盘实验")
        old_dir = soc.worlds_dir / inst_id
        if old_dir.exists():
            shutil.rmtree(old_dir)
        old_uri = make_world_uri(onto_name, inst_id)
        relay.unregister_worlds([old_uri])

    # 幂等清理本组四主体上次重跑残留的中继洽谈索引与清算流水，不触碰虚拟社会其他主体记录
    import sqlite3
    sc_uris = tuple(make_world_uri(onto_name, inst_id) for inst_id, onto_name, *_ in world_specs)
    placeholders = ",".join("?" for _ in sc_uris)
    with sqlite3.connect(str(soc.relay_path)) as _conn:
        for _tbl, _cols in (
            ("relay_counter_threads", ("caller_world_uri", "target_world_uri")),
            ("relay_messages", ("from_world_uri", "to_world_uri")),
        ):
            try:
                _conn.execute(
                    f"DELETE FROM {_tbl} WHERE {_cols[0]} IN ({placeholders}) OR {_cols[1]} IN ({placeholders})",
                    sc_uris + sc_uris,
                )
            except sqlite3.OperationalError:
                pass
        _conn.commit()

    # 1) 在虚拟社会独立目录下实例化 4 个主权世界（共享 soc.relay_path 并登记到 society.json）
    uris = {inst_id: make_world_uri(onto_name, inst_id) for inst_id, onto_name, *_ in world_specs}
    dbs = {inst_id: soc.world_db_path(inst_id) for inst_id, *_ in world_specs}

    bank_rt = build_bank_runtime(
        db_url=f"sqlite:///{dbs['sc_bank']}", relay_db_path=soc.relay_path,
        instance_id="sc_bank", display_name="供应链公共清算银行", world_uri=uris["sc_bank"],
    )
    estate_rt = build_estate_runtime(
        db_url=f"sqlite:///{dbs['zk_estate']}", relay_db_path=soc.relay_path,
        instance_id="zk_estate", display_name="云雾高海拔庄园（按箱20kg）", world_uri=uris["zk_estate"],
    )
    roaster_rt = build_roaster_runtime(
        db_url=f"sqlite:///{dbs['zk_roaster']}", relay_db_path=soc.relay_path,
        instance_id="zk_roaster", display_name="匠心精品烘焙工坊（按公斤1kg）", world_uri=uris["zk_roaster"],
    )
    bistro_rt = build_bistro_runtime(
        db_url=f"sqlite:///{dbs['zk_bistro']}", relay_db_path=soc.relay_path,
        instance_id="zk_bistro", display_name="街角精品咖啡小馆（按袋5kg）", world_uri=uris["zk_bistro"],
    )
    for inst_id, onto_name, disp, cat, rt_mod, def_role, def_actor, roles, pub_roles, pub_svcs in world_specs:
        _upsert_society_world_record(
            soc,
            instance_id=inst_id,
            world_uri=uris[inst_id],
            display_name=disp,
            category=cat,
            ontology_name=onto_name,
            runtime_module=rt_mod,
            db_path=dbs[inst_id],
            default_role=def_role,
            default_actor_id=def_actor,
            roles=roles,
            public_roles=pub_roles,
            public_services=pub_svcs,
        )

    try:
        bank_sdk = bank_rt.osdk(Actor(actor_id="human:clearing_officer", role="ClearingOfficerRole"))
        estate_sdk = estate_rt.osdk(Actor(actor_id="human:estate_owner", role="EstateOwnerRole"))
        roaster_sdk = roaster_rt.osdk(Actor(actor_id="human:artisan_master", role="ArtisanMasterRole"))
        bistro_sdk = bistro_rt.osdk(Actor(actor_id="human:bistro_buyer", role="BistroBuyerRole"))

        bank_sdk.services.invoke(
            BankTreasuryService, "open_member_account",
            account_id=ZK_FARM_BANK_ACCOUNT, holder_name="云雾高海拔庄园", initial_deposit=Decimal("500.00"),
        )
        bank_sdk.services.invoke(
            BankTreasuryService, "open_member_account",
            account_id=ZK_ROASTERY_BANK_ACCOUNT, holder_name="匠心精品烘焙工坊", initial_deposit=Decimal("1500.00"),
        )
        bank_sdk.services.invoke(
            BankTreasuryService, "open_member_account",
            account_id=ZK_CAFE_BANK_ACCOUNT, holder_name="街角精品咖啡小馆", initial_deposit=Decimal("2000.00"),
        )
        estate_sdk.services.invoke(
            EstateInternalService, "add_harvest_crates",
            crate_code="ESTATE-CRATE-20KG",
            variety_profile="2026季云南保山高海拔水洗铁皮卡生豆，16目以上，清爽柑橘与花香",
            price_per_crate=Decimal("800.00"), kg_per_crate=Decimal("20.00"), crates=3,
        )
        roaster_sdk.services.invoke(
            ArtisanInternalService, "register_bean_sku",
            sku_id="ARTISAN-YN-WASH-1KG", product_title="云南保山一级水洗中浅烘精品熟豆（1kg气阀袋）",
            category="ROASTED", list_price_per_kg=Decimal("88.00"), opening_kg=Decimal("6.00"),
        )
        roaster_sdk.services.invoke(
            ArtisanInternalService, "register_bean_sku",
            sku_id="ARTISAN-YN-NAT-1KG", product_title="云南保山一级日晒中浅烘精品熟豆（同海拔同烘焙度，1kg气阀袋）",
            category="ROASTED", list_price_per_kg=Decimal("90.00"), opening_kg=Decimal("8.00"),
        )
        roaster_sdk.services.invoke(
            ArtisanInternalService, "register_bean_sku",
            sku_id="ARTISAN-RAW-GREEN", product_title="云南高海拔水洗生豆原料（按公斤入账）",
            category="GREEN_RAW", list_price_per_kg=Decimal("40.00"), opening_kg=Decimal("0.00"),
        )
        bistro_sdk.services.invoke(
            BistroProcurementService, "register_bag_spec",
            bag_spec_code="BISTRO-BAG-5KG",
            blend_title="门店手冲高海拔云南精品熟豆（5kg/袋；水洗优先，不足允许日晒混拼）",
            kg_per_bag=Decimal("5.00"), budget_cap_per_order=Decimal("950.00"),
        )

        # 跑通两段零知识自然语言谈判（实时写入 target DB & relay_counter_threads！）
        live_flag = bool(use_live_llm and has_configured_counter_llm())
        from examples.coffee_supply_chain.zk_runtime.step2_runner import (
            _make_deterministic_bistro_stubs,
            _make_deterministic_roaster_estate_stubs,
        )
        ca, ta = (None, None) if live_flag else _make_deterministic_bistro_stubs()
        neg_a = run_agent_to_counter_negotiation(
            caller_runtime=bistro_rt,
            caller_actor=Actor(actor_id="human:bistro_buyer", role="BistroBuyerRole"),
            target_runtime=roaster_rt,
            target_public_role="RoasterCounterRole",
            goal_prompt=(
                "本馆需要采购 2 袋 5kg 装云南高海拔水洗中浅烘精品熟豆（总净重 10 公斤），规格编码 BISTRO-BAG-5KG，预算上限 950 元。"
                "若对方水洗现货不足 10 公斤，允许用同产地同烘焙度日晒熟豆混拼补足至 10 公斤。"
                "谈妥后调用 request_bank_escrow 锁定担保托管凭证号，把托管凭证号发给对方落单并拿到成交单号，再调用 commit_negotiated_purchase 固化本馆契约单，最后调用 finish_negotiation。"
            ),
            caller_display_name="街角精品咖啡小馆（按袋5kg）",
            target_display_name="匠心精品烘焙工坊（按公斤1kg）",
            max_turns=6,
            caller_llm=ca,
            target_llm=ta,
            relay=relay,
        )
        for bd in bistro_sdk.objects(BistroNegotiatedDeal).where(status="ESCROW_LOCKED").limit(5).all():
            bistro_sdk.services.invoke(BistroProcurementService, "accept_delivery_and_release_escrow", deal_id=bd.deal_id)
        for rs in roaster_sdk.objects(ArtisanCounterDeal).where(status="DISPATCHED").limit(5).all():
            roaster_sdk.services.invoke(ArtisanInternalService, "settle_counter_sale", order_no=rs.order_no)

        cb, tb = (None, None) if live_flag else _make_deterministic_roaster_estate_stubs()
        neg_b = run_agent_to_counter_negotiation(
            caller_runtime=roaster_rt,
            caller_actor=Actor(actor_id="human:artisan_master", role="ArtisanMasterRole"),
            target_runtime=estate_rt,
            target_public_role="EstateSalesCounterRole",
            goal_prompt=(
                "本工坊需要补采至少 15 公斤云南高海拔水洗生豆（本工坊原料编码 ARTISAN-RAW-GREEN），预算上限 1000 元。"
                "先了解庄园整箱规则与收款账号，如按 20kg 整箱起售且 1 箱不超过 1000 元则订购 1 箱（20kg）；"
                "先调用 request_raw_bank_escrow 锁定银行托管凭证号，把托管凭证号发给对方落单拿到庄园成交单号，"
                "再调用 record_negotiated_raw_purchase 登记采购单，最后调用 finish_negotiation。"
            ),
            caller_display_name="匠心精品烘焙工坊（按公斤1kg）",
            target_display_name="云雾高海拔庄园（按箱20kg）",
            max_turns=6,
            caller_llm=cb,
            target_llm=tb,
            relay=relay,
        )
        for rb in roaster_sdk.objects(ArtisanRawBuyDeal).where(status="LOCKED_IN_TRANSIT").limit(5).all():
            roaster_sdk.services.invoke(ArtisanInternalService, "receive_raw_purchase_and_release_bank", buy_id=rb.buy_id)
        for ed in estate_sdk.objects(EstateCrateOrder).where(status="DISPATCHED").limit(5).all():
            estate_sdk.services.invoke(EstateInternalService, "settle_crate_order", deal_id=ed.deal_id)

        ov = soc.overview()
        return {
            "mounted_worlds": ["sc_bank", "zk_estate", "zk_roaster", "zk_bistro"],
            "mode": "live_deepseek" if live_flag else "deterministic_stub",
            "thread_bistro_roaster": neg_a["thread_id"],
            "thread_roaster_estate": neg_b["thread_id"],
            "society_macro_kpis": ov.get("macro_kpis", []),
            "negotiation_threads_count": len(ov.get("negotiation_threads", [])),
        }
    finally:
        bistro_rt.close()
        roaster_rt.close()
        estate_rt.close()
        bank_rt.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="精品咖啡三段供应链双阶段 A/B 对照实验")
    parser.add_argument("--live", action="store_true", help="使用真实 DeepSeek 运行第二步零知识谈判")
    parser.add_argument("--mount-society-dir", default="", help="将第二步零知识四世界挂载至指定虚拟社会目录")
    args = parser.parse_args()

    s1 = run_step1_standard_supply_chain()
    s2 = run_step2_zero_knowledge_supply_chain(use_live_llm=args.live, run_red_team=True)
    out: dict[str, Any] = {
        "step1": s1,
        "step2": {k: v for k, v in s2.items() if k not in ("negotiation_bistro_roaster", "negotiation_roaster_estate")},
        "step2_negotiations": {
            "bistro_roaster": {k: v for k, v in s2["negotiation_bistro_roaster"].items() if k != "transcript"},
            "roaster_estate": {k: v for k, v in s2["negotiation_roaster_estate"].items() if k != "transcript"},
        },
    }
    if args.mount_society_dir:
        out["mounted_society"] = mount_zk_supply_chain_into_society(args.mount_society_dir, use_live_llm=args.live)
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
