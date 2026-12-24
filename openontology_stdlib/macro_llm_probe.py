"""Event-Triggered LLM vs Fast-Brain Crisis Comparison Probe (RFC-0008 Phase 4).

Compares the deterministic in-process ``BoundedRationalityPersonBrain`` against a real
DeepSeek LLM decision maker operating STRICTLY on local natural-person observations
(balance sheet, wage, CPI, inflation expectation, unemployment rate) — ZERO browser,
100% pure OSDK/@sop JSON protocol.
"""

from __future__ import annotations

import json
import os
import time
import urllib.request
from decimal import Decimal
from pathlib import Path
from typing import Any

from openontology.objectives import PersonObjectiveSpec, SurvivalFloorSpec

from .l1.natural_person import NaturalPerson, PersonBalanceSheet, PersonEmploymentLink
from .person_pool import BoundedRationalityPersonBrain


def _call_deepseek_json(prompt: str, *, model: str = "deepseek-chat", timeout_s: int = 25) -> dict[str, Any]:
    api_key = os.environ.get("OO_SIM_API_KEY") or os.environ.get("DEEPSEEK_API_KEY")
    if not api_key:
        raise RuntimeError("DEEPSEEK_API_KEY not configured")
    base_url = os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/")
    url = f"{base_url}/chat/completions"
    payload = {
        "model": model,
        "temperature": 0.2,
        "response_format": {"type": "json_object"},
        "messages": [
            {
                "role": "system",
                "content": (
                    "你是一个微观经济实验中的理性自然人决策体，只能依据自己的私有资产负债表、"
                    "就业工资与公开宏观指标做本期工作工时与消费支出决策。请严格输出合法 JSON，不要附带 Markdown 代码块。"
                ),
            },
            {"role": "user", "content": prompt},
        ],
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    content = data["choices"][0]["message"]["content"]
    return json.loads(content)


def run_llm_crisis_comparison(results_json_path: str | Path | None = None) -> dict[str, Any]:
    """Compare Fast Bounded-Rational Brain vs Real DeepSeek LLM across Calm vs Deflation-Crisis states."""
    brain = BoundedRationalityPersonBrain()
    strata = [
        {"tier": "high", "label_zh": "高净值家庭", "deposit": Decimal("2400.00"), "equity": Decimal("1800.00"), "wage": Decimal("9.00")},
        {"tier": "mid", "label_zh": "中产家庭", "deposit": Decimal("480.00"), "equity": Decimal("320.00"), "wage": Decimal("6.60")},
        {"tier": "low", "label_zh": "底层工薪家庭", "deposit": Decimal("95.00"), "equity": Decimal("0.00"), "wage": Decimal("5.10")},
    ]
    regimes = [
        {
            "key": "calm",
            "label_zh": "平稳期（通胀 +1%，失业 4%）",
            "goods_price": Decimal("14.00"),
            "pi_e": Decimal("0.0100"),
            "unemp": Decimal("0.0400"),
            "headline": "经济平稳运行，预期通胀 +1%，全社会失业率 4%，银行信贷充裕。",
        },
        {
            "key": "crisis",
            "label_zh": "通缩恐慌冲击期（预期通缩 -9%，失业 18%，银行违约）",
            "goods_price": Decimal("13.20"),
            "pi_e": Decimal("-0.0900"),
            "unemp": Decimal("0.1800"),
            "headline": "大型企业违约冲击银行资本，市场预期未来持续通缩 -9%，全社会失业率飙升至 18%，银行收紧放贷。",
        },
    ]

    comparisons: list[dict[str, Any]] = []
    api_ok = True
    api_error = ""
    t0 = time.perf_counter()

    for st in strata:
        for reg in regimes:
            person = NaturalPerson(
                person_id=f"probe:{st['tier']}",
                full_name=st["label_zh"],
                survival_floor=Decimal("1.50"),
                crra_gamma=Decimal("1.35"),
                leisure_weight=Decimal("0.55"),
                wealth_weight=Decimal("0.42"),
                loss_aversion=Decimal("2.10"),
                max_hours_per_period=Decimal("120.00"),
                inflation_expectation=reg["pi_e"],
            )
            bs = PersonBalanceSheet(
                person_id=person.person_id,
                deposit_balance=st["deposit"],
                equity_market_value=st["equity"],
                net_worth=st["deposit"] + st["equity"],
            )
            link = PersonEmploymentLink(
                link_id="L-PROBE",
                person_id=person.person_id,
                employer_org="firm:dn_0",
                bound_role="Worker",
                wage_rate=(st["wage"] * Decimal("0.82")).quantize(Decimal("0.01")),
                contracted_hours=Decimal("72.00"),
                status="active",
            )
            obj = PersonObjectiveSpec(
                survival_floor=SurvivalFloorSpec(min_consumption_qty=Decimal("1.50")),
                crra_gamma=Decimal("1.35"),
                leisure_weight=Decimal("0.55"),
                wealth_weight=Decimal("0.42"),
                loss_aversion_lambda=Decimal("2.10"),
                precautionary_sensitivity=Decimal("3.50"),
                max_hours_per_period=Decimal("120.00"),
            )
            fast_dec = brain.decide_period(
                person=person,
                balance_sheet=bs,
                objective=obj,
                active_employment=link,
                goods_price=reg["goods_price"],
                unearned_income=Decimal("0.00"),
                prior_real_net_worth=(bs.net_worth / Decimal("14.00")).quantize(Decimal("0.01")),
                perceived_unemployment_rate=reg["unemp"],
            )
            fast_cash_avail = float(st["deposit"] + fast_dec.chosen_labor_hours * link.wage_rate)
            fast_spend_ratio = round(float(fast_dec.chosen_consumption_spend) / max(1.0, fast_cash_avail) * 100.0, 1)

            llm_entry: dict[str, Any] = {"available": False}
            if api_ok:
                prompt = (
                    f"你的身份：{st['label_zh']}\n"
                    f"当前银行存款：{st['deposit']} 元；股票市值：{st['equity']} 元。\n"
                    f"当前岗位税后时薪：{link.wage_rate} 元/小时，本期最高可工作 {link.contracted_hours} 小时（总时间上限 120 小时，剩余为闲暇）。\n"
                    f"当前消费品单价：{reg['goods_price']} 元/篮；基本生存底线：至少购买 1.50 篮（约 {float(reg['goods_price']) * 1.5:.1f} 元）。\n"
                    f"当前宏观情境：{reg['headline']}\n"
                    "请决定本期的工作工时（0~72 之间）与消费支出金额（不得超过 存款 + 工资），并给出一句中文理由。\n"
                    "严格输出 JSON：{\"labor_hours\": 数字, \"consumption_spend\": 数字, \"rationale_zh\": \"一句话中文决策理由\"}"
                )
                try:
                    ans = _call_deepseek_json(prompt)
                    lh = max(0.0, min(72.0, float(ans.get("labor_hours", 0))))
                    llm_cash_avail = float(st["deposit"]) + lh * float(link.wage_rate)
                    cs = max(0.0, min(llm_cash_avail, float(ans.get("consumption_spend", 0))))
                    llm_entry = {
                        "available": True,
                        "labor_hours": round(lh, 1),
                        "consumption_spend": round(cs, 2),
                        "consumption_qty": round(cs / float(reg["goods_price"]), 2),
                        "spend_ratio_pct": round(cs / max(1.0, llm_cash_avail) * 100.0, 1),
                        "rationale_zh": str(ans.get("rationale_zh", ""))[:120],
                    }
                except Exception as exc:
                    api_ok = False
                    api_error = str(exc)[:180]

            comparisons.append(
                {
                    "tier": st["tier"],
                    "tier_zh": st["label_zh"],
                    "regime": reg["key"],
                    "regime_zh": reg["label_zh"],
                    "fast_brain": {
                        "labor_hours": float(fast_dec.chosen_labor_hours),
                        "consumption_spend": float(fast_dec.chosen_consumption_spend),
                        "consumption_qty": float(fast_dec.chosen_consumption_qty),
                        "spend_ratio_pct": fast_spend_ratio,
                    },
                    "deepseek_llm": llm_entry,
                }
            )

    # Summarize cross-tier & crisis shifts
    def _find(tier: str, reg: str) -> dict[str, Any]:
        return next(x for x in comparisons if x["tier"] == tier and x["regime"] == reg)

    fast_low_mpc_gt_high = _find("low", "calm")["fast_brain"]["spend_ratio_pct"] > _find("high", "calm")["fast_brain"]["spend_ratio_pct"]
    fast_crisis_cuts_spend = all(
        _find(t, "crisis")["fast_brain"]["consumption_spend"] < _find(t, "calm")["fast_brain"]["consumption_spend"]
        for t in ("high", "mid", "low")
    )
    llm_available_all = all(x["deepseek_llm"].get("available") for x in comparisons)
    llm_low_mpc_gt_high = (
        _find("low", "calm")["deepseek_llm"]["spend_ratio_pct"] > _find("high", "calm")["deepseek_llm"]["spend_ratio_pct"]
        if llm_available_all
        else False
    )
    llm_crisis_cuts_spend = (
        sum(
            1
            for t in ("high", "mid", "low")
            if _find(t, "crisis")["deepseek_llm"]["consumption_spend"] < _find(t, "calm")["deepseek_llm"]["consumption_spend"]
        )
        if llm_available_all
        else 0
    )

    probe = {
        "model": "deepseek-chat",
        "elapsed_seconds": round(time.perf_counter() - t0, 2),
        "llm_live_verified": llm_available_all,
        "api_error": api_error,
        "summary": {
            "fast_low_mpc_gt_high": fast_low_mpc_gt_high,
            "fast_crisis_cuts_all_tiers": fast_crisis_cuts_spend,
            "llm_low_mpc_gt_high": llm_low_mpc_gt_high,
            "llm_crisis_cut_tier_count": llm_crisis_cuts_spend,
        },
        "comparisons": comparisons,
    }

    if results_json_path is not None:
        p = Path(results_json_path)
        if p.exists():
            data = json.loads(p.read_text(encoding="utf-8"))
            data["llm_crisis_probe"] = probe
            p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    return probe


__all__ = ["run_llm_crisis_comparison"]
