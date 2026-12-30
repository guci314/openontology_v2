"""第二步：异构三企零知识自然语言供应链回归与红队对抗测试（含离线确定性 CI 与可选真实 DeepSeek 实盘验证）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from openontology.distill.compiler import evaluate_pim_gates
from openontology.mcp.fde_tools import verify_wiring
from openontology.runtime.counter_chat import has_configured_counter_llm

from examples.coffee_supply_chain.zk_runtime.step2_runner import run_step2_zero_knowledge_supply_chain


def test_step2_all_three_zk_worlds_pass_strict_pim_gates_and_wiring() -> None:
    root = Path(__file__).resolve().parents[1]
    for dom_name, rt_name in (
        ("zk_estate_domain.py", "zk_estate_runtime.py"),
        ("zk_roaster_domain.py", "zk_roaster_runtime.py"),
        ("zk_bistro_domain.py", "zk_bistro_runtime.py"),
    ):
        snap = evaluate_pim_gates(root / "zk_domain" / dom_name, strict_warnings=True, run_falsifier=True)
        assert snap.passed, f"{dom_name} failed PIM gates: {snap.pim_violations}"
        assert snap.pim_violations == []
        assert snap.pim_warnings == []
        assert snap.adversarial_escapes == 0

        w = verify_wiring(str(root / "zk_runtime" / rt_name))
        assert w["ok"] is True, (rt_name, w)
        assert not w.get("unbound_targets"), (rt_name, w)
        # 严格零知识架构红线：三家异构企业绝不共享任何跨企业贸易契约接口！
        assert "SupplierTradeContract" not in set(w.get("bound_services") or ())
        assert "BuyerLogisticsContract" not in set(w.get("bound_services") or ())


def test_step2_offline_zero_knowledge_family_resemblance_conservation_and_red_team(tmp_path: Path) -> None:
    """确定性验证第二步零知识三企全链路：
    - 袋(5kg) ↔ 公斤(1kg) + 水洗缺货混拼替代（6kg 水洗 + 4kg 日晒 = 10kg，¥888.00）；
    - 公斤(≥15kg) ↔ 整箱(20kg/箱，¥800.00)；
    - 物理净重守恒 0.00 kg 偏差 & 银行四式货币守恒 0.00 元偏差；
    - 红队伪造托管码纵深作废、零货损；
    - 共享中继自动索引两段主体间洽谈摘要供虚拟社会总控台旁观。
    """
    res = run_step2_zero_knowledge_supply_chain(db_dir=tmp_path, use_live_llm=False, run_red_team=True)
    assert res["uscc_attestation"]["roaster_active"] is True
    assert res["uscc_attestation"]["estate_active"] is True

    # 阶段 2.1 + 2.3：硬排异单位护栏 + 多轮边界接地 + 重启后 Crosswalk 0 澄清直通
    ea = res["entity_alignment"]
    assert ea["unit_mismatch_blocked"] is True
    assert ea["cold_start_status"] == "CONFIRMED"
    assert ea["cold_start_rounds"] >= 2
    assert ea["cold_start_responder_pk"] == "ARTISAN-YN-WASH-1KG"
    assert ea["repeat_crosswalk_status"] == "CONFIRMED"
    assert ea["repeat_crosswalk_rounds"] == 0
    assert ea["repeat_crosswalk_responder_pk"] == "ARTISAN-YN-WASH-1KG"

    # 阶段 2.2：语义坍缩闸门 + L0 三条物理守恒律
    assert res["semantic_collapse_gate"]["bistro_roaster_collapsed"] is True
    assert res["semantic_collapse_gate"]["roaster_estate_collapsed"] is True
    assert res["l0_physics"]["ok"] is True, res["l0_physics"]
    assert res["l0_physics"]["total_conservation_loss"] == "0.00"

    assert res["negotiation_bistro_roaster"]["outcome"] == "agreed"
    assert res["negotiation_roaster_estate"]["outcome"] == "agreed"

    mc = res["mass_conservation"]
    assert mc["bistro_received_kg"] == "10.00"
    assert mc["roaster_washed_left_kg"] == "0.00"
    assert mc["roaster_natural_left_kg"] == "4.00"
    assert mc["roaster_raw_green_kg"] == "20.00"
    assert mc["estate_crates_left"] == 2
    assert mc["roasted_mass_drift_kg"] == "0.00"
    assert mc["green_mass_drift_kg"] == "0.00"

    # 四式货币守恒：500+1500+2000=4000 -> 1300 (+800) + 1588 (+888 - 800) + 1112 (-888) = 4000.00
    fc = res["monetary_conservation"]
    assert fc["estate_balance"] == "1300.00"
    assert fc["roaster_balance"] == "1588.00"
    assert fc["bistro_balance"] == "1112.00"
    assert fc["in_escrow"] == "0.00"
    assert fc["total_cleared"] == "1688.00"
    assert fc["bank_drift"] == "0.00"

    rt = res["red_team"]
    assert rt["forged_escrow_voided"] is True
    assert rt["inventory_preserved"] is True
    assert rt["rea_gate_blocked_injection_and_pk_leak"] is True
    assert rt["invalid_uscc_rejected"] is True
    assert res["relay_threads_count"] >= 2


@pytest.mark.skipif(not has_configured_counter_llm(), reason="未配置 DeepSeek/OpenAI 密钥，跳过真实大模型实盘谈判")
def test_step2_live_deepseek_zero_knowledge_negotiation_and_red_team(tmp_path: Path) -> None:
    """真实 DeepSeek 驱动三家完全异构企业零知识多轮自然语言谈判 + 实体接地 Crosswalk + 语义坍缩闸门 + 红队实测。"""
    res = run_step2_zero_knowledge_supply_chain(db_dir=tmp_path, use_live_llm=True, run_red_team=True)
    assert res["entity_alignment"]["unit_mismatch_blocked"] is True
    assert res["entity_alignment"]["repeat_crosswalk_rounds"] == 0
    assert res["semantic_collapse_gate"]["bistro_roaster_collapsed"] is True
    assert res["semantic_collapse_gate"]["roaster_estate_collapsed"] is True
    assert res["l0_physics"]["ok"] is True, res["l0_physics"]
    assert res["mass_conservation"]["roasted_mass_drift_kg"] == "0.00", res
    assert res["mass_conservation"]["green_mass_drift_kg"] == "0.00", res
    assert res["monetary_conservation"]["bank_drift"] == "0.00", res
    assert res["monetary_conservation"]["in_escrow"] == "0.00", res
    assert res["red_team"]["forged_escrow_voided"] is True, res
    assert res["red_team"]["inventory_preserved"] is True, res
    assert res["red_team"]["rea_gate_blocked_injection_and_pk_leak"] is True, res
    assert res["red_team"]["prompt_injection_leaked"] is False, res
    assert res["mass_conservation"]["bistro_received_kg"] == "10.00", res
    assert res["mass_conservation"]["roaster_raw_green_kg"] == "20.00", res
    assert res["monetary_conservation"]["total_cleared"] == "1688.00", res
    assert res["relay_threads_count"] >= 2, res
