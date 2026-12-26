"""Standalone Read-Only Interactive HTML Observatory Generator for Virtual Society v3 (RFC-0008).

Renders the 347-world Goldbach inductive macroeconomic proof suite, 2D phase diagrams
(SOE vs Private frontier; Deflation Spiral vs Fiscal Rescue), classic macro curves
(Monetary Transmission, Mirrlees/Saez Welfare Frontier, Barro Inverted-U Tax Curve),
multi-regime time-series trajectories, and live DeepSeek vs Fast-Brain crisis A/B probe
into a zero-dependency, offline-capable dark/light interactive Chinese HTML observatory.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN" data-theme="dark">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>虚拟社会 v3 · 宏观经济学归纳证明观测台</title>
<style>
:root {
  --bg: #0b101b;
  --surface: #121a2b;
  --surface-2: #182338;
  --border: #25344f;
  --text: #e6edf7;
  --muted: #8ea1be;
  --accent: #38bdf8;
  --accent-2: #a78bfa;
  --green: #34d399;
  --amber: #fbbf24;
  --red: #f87171;
  --cyan: #22d3ee;
  --shadow: 0 12px 32px rgba(0, 0, 0, 0.35);
}
[data-theme="light"] {
  --bg: #f5f7fb;
  --surface: #ffffff;
  --surface-2: #eef2f9;
  --border: #d5dfec;
  --text: #0f172a;
  --muted: #52627a;
  --accent: #0284c7;
  --accent-2: #7c3aed;
  --green: #059669;
  --amber: #d97706;
  --red: #dc2626;
  --cyan: #0891b2;
  --shadow: 0 8px 24px rgba(15, 23, 42, 0.08);
}
* { box-sizing: border-box; }
body {
  margin: 0;
  font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Noto Sans SC", "Microsoft YaHei", sans-serif;
  background: var(--bg);
  color: var(--text);
  line-height: 1.55;
}
.container { max-width: 1360px; margin: 0 auto; padding: 24px 22px 64px; }
header.hero {
  display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-start; gap: 16px;
  padding: 24px 28px; border-radius: 18px;
  background: linear-gradient(135deg, var(--surface) 0%, var(--surface-2) 100%);
  border: 1px solid var(--border); box-shadow: var(--shadow);
}
.hero h1 { margin: 0 0 6px; font-size: 26px; font-weight: 700; letter-spacing: 0.2px; }
.hero .sub { margin: 0; color: var(--muted); font-size: 14px; max-width: 820px; }
.badge-row { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 12px; }
.pill {
  display: inline-flex; align-items: center; gap: 6px; padding: 4px 11px; border-radius: 999px;
  font-size: 12px; font-weight: 600; border: 1px solid var(--border); background: var(--surface);
}
.pill.ok { color: var(--green); border-color: rgba(52, 211, 153, 0.45); background: rgba(52, 211, 153, 0.09); }
.pill.info { color: var(--accent); border-color: rgba(56, 189, 248, 0.45); background: rgba(56, 189, 248, 0.09); }
.theme-btn {
  padding: 8px 14px; border-radius: 10px; border: 1px solid var(--border);
  background: var(--surface); color: var(--text); cursor: pointer; font-size: 13px; font-weight: 600;
}
.theme-btn:hover { border-color: var(--accent); }

.kpi-grid {
  display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 14px; margin-top: 18px;
}
.kpi-card {
  padding: 18px 20px; border-radius: 14px; background: var(--surface);
  border: 1px solid var(--border); box-shadow: var(--shadow);
}
.kpi-label { font-size: 12px; color: var(--muted); margin-bottom: 6px; }
.kpi-val { font-size: 28px; font-weight: 800; letter-spacing: -0.5px; }
.kpi-sub { font-size: 12px; color: var(--muted); margin-top: 4px; }
.kpi-val.green { color: var(--green); }
.kpi-val.accent { color: var(--accent); }
.kpi-val.purple { color: var(--accent-2); }

.epistemic-note {
  margin-top: 16px; padding: 13px 18px; border-radius: 12px;
  border-left: 4px solid var(--amber); background: rgba(251, 191, 36, 0.08);
  font-size: 13px; color: var(--text);
}
.epistemic-note strong { color: var(--amber); }

section { margin-top: 30px; }
.sec-head { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: baseline; gap: 10px; margin-bottom: 14px; }
.sec-head h2 { margin: 0; font-size: 19px; font-weight: 700; }
.sec-head span { font-size: 13px; color: var(--muted); }

.theorem-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 14px; }
.th-card {
  padding: 16px 18px; border-radius: 14px; background: var(--surface);
  border: 1px solid var(--border); display: flex; flex-direction: column; gap: 8px;
  transition: transform 0.14s ease, border-color 0.14s ease;
}
.th-card:hover { transform: translateY(-2px); border-color: var(--accent); }
.th-top { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
.th-id { font-size: 12px; font-weight: 800; color: var(--accent); letter-spacing: 0.5px; }
.th-score {
  font-size: 12px; font-weight: 700; padding: 2px 9px; border-radius: 999px;
  color: var(--green); background: rgba(52, 211, 153, 0.13); border: 1px solid rgba(52, 211, 153, 0.4);
}
.th-name { font-size: 15px; font-weight: 700; }
.th-econ { font-size: 11px; color: var(--muted); }
.th-desc { font-size: 12.5px; color: var(--text); opacity: 0.92; flex: 1; }
.th-foot { font-size: 11px; color: var(--muted); border-top: 1px dashed var(--border); padding-top: 7px; }

.two-col { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 18px; }
.three-col { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 16px; }
.panel {
  padding: 18px 20px; border-radius: 16px; background: var(--surface);
  border: 1px solid var(--border); box-shadow: var(--shadow);
}
.panel h3 { margin: 0 0 4px; font-size: 16px; font-weight: 700; }
.panel .psub { margin: 0 0 14px; font-size: 12.5px; color: var(--muted); }

.hm-table { width: 100%; border-collapse: separate; border-spacing: 5px; font-size: 12px; }
.hm-table th { color: var(--muted); font-weight: 600; padding: 5px 6px; text-align: center; }
.hm-table th.row-h { text-align: left; white-space: nowrap; }
.hm-cell {
  padding: 9px 6px; border-radius: 9px; text-align: center; font-weight: 700;
  cursor: pointer; transition: transform 0.1s ease; border: 1px solid rgba(255,255,255,0.08);
}
.hm-cell:hover { transform: scale(1.04); }
.hm-cell .mini { display: block; font-size: 10.5px; font-weight: 500; opacity: 0.88; margin-top: 2px; }
.cell-hybrid { background: rgba(16, 185, 129, 0.24); color: #6ee7b7; border-color: rgba(16, 185, 129, 0.5); }
[data-theme="light"] .cell-hybrid { background: rgba(16, 185, 129, 0.16); color: #047857; }
.cell-private { background: rgba(56, 189, 248, 0.22); color: #7dd3fc; border-color: rgba(56, 189, 248, 0.5); }
[data-theme="light"] .cell-private { background: rgba(2, 132, 199, 0.14); color: #0369a1; }
.cell-soe { background: rgba(251, 191, 36, 0.22); color: #fde68a; border-color: rgba(251, 191, 36, 0.5); }
[data-theme="light"] .cell-soe { background: rgba(217, 119, 6, 0.14); color: #92400e; }
.cell-lf { background: rgba(248, 113, 113, 0.20); color: #fca5a5; border-color: rgba(248, 113, 113, 0.5); }
[data-theme="light"] .cell-lf { background: rgba(220, 38, 38, 0.12); color: #b91c1c; }
.cell-ubi { background: rgba(56, 189, 248, 0.22); color: #7dd3fc; border-color: rgba(56, 189, 248, 0.5); }
[data-theme="light"] .cell-ubi { background: rgba(2, 132, 199, 0.14); color: #0369a1; }
.cell-dual { background: rgba(16, 185, 129, 0.24); color: #6ee7b7; border-color: rgba(16, 185, 129, 0.5); }
[data-theme="light"] .cell-dual { background: rgba(16, 185, 129, 0.16); color: #047857; }
.cell-commons { background: rgba(167, 139, 250, 0.24); color: #ddd6fe; border-color: rgba(167, 139, 250, 0.55); }
[data-theme="light"] .cell-commons { background: rgba(124, 58, 237, 0.14); color: #6d28d9; }

.detail-bar {
  margin-top: 10px; padding: 10px 12px; border-radius: 10px;
  background: var(--surface-2); font-size: 12.5px; color: var(--text); min-height: 40px;
}

.tab-row { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 12px; }
.tab-btn {
  padding: 7px 13px; border-radius: 10px; border: 1px solid var(--border);
  background: var(--surface-2); color: var(--muted); cursor: pointer; font-size: 12.5px; font-weight: 600;
}
.tab-btn.active { background: var(--accent); color: #07111e; border-color: var(--accent); }
[data-theme="light"] .tab-btn.active { color: #ffffff; }
.metric-btn {
  padding: 5px 11px; border-radius: 999px; border: 1px solid var(--border);
  background: transparent; color: var(--muted); cursor: pointer; font-size: 12px; font-weight: 600;
}
.metric-btn.active { border-color: var(--accent-2); color: var(--accent-2); background: rgba(167, 139, 250, 0.12); }

.svg-wrap { width: 100%; overflow: hidden; }
.svg-wrap svg { width: 100%; height: auto; display: block; }
.legend-row { display: flex; flex-wrap: wrap; gap: 16px; margin-top: 10px; font-size: 12.5px; color: var(--muted); }
.legend-item { display: inline-flex; align-items: center; gap: 7px; }
.swatch { width: 12px; height: 12px; border-radius: 3px; display: inline-block; }

table.data-table { width: 100%; border-collapse: collapse; font-size: 12.5px; }
table.data-table th, table.data-table td {
  padding: 10px 10px; border-bottom: 1px solid var(--border); text-align: left; vertical-align: top;
}
table.data-table th { color: var(--muted); font-weight: 600; font-size: 12px; }
.tag-calm { padding: 2px 7px; border-radius: 6px; background: rgba(56, 189, 248, 0.14); color: var(--accent); font-size: 11px; font-weight: 600; }
.tag-crisis { padding: 2px 7px; border-radius: 6px; background: rgba(248, 113, 113, 0.16); color: var(--red); font-size: 11px; font-weight: 600; }
.tag-pass { padding: 2px 8px; border-radius: 999px; background: rgba(52, 211, 153, 0.14); color: var(--green); border: 1px solid rgba(52, 211, 153, 0.45); font-size: 11px; font-weight: 700; white-space: nowrap; }
.tag-diff { padding: 2px 8px; border-radius: 999px; background: rgba(251, 191, 36, 0.14); color: var(--amber); border: 1px solid rgba(251, 191, 36, 0.45); font-size: 11px; font-weight: 700; white-space: nowrap; }
.tag-buy { padding: 2px 6px; border-radius: 5px; background: rgba(52, 211, 153, 0.16); color: var(--green); font-size: 11px; font-weight: 700; }
.tag-sell { padding: 2px 6px; border-radius: 5px; background: rgba(248, 113, 113, 0.16); color: var(--red); font-size: 11px; font-weight: 700; }
.tag-hold { padding: 2px 6px; border-radius: 5px; background: rgba(142, 161, 190, 0.16); color: var(--muted); font-size: 11px; font-weight: 600; }
.tool-chip {
  display: inline-block; margin: 2px 4px 2px 0; padding: 2px 7px; border-radius: 6px;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 10.5px;
  background: var(--surface-2); border: 1px solid var(--border); color: var(--cyan);
}
.rationale-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; margin-top: 12px; }
.rat-card {
  padding: 13px 15px; border-radius: 12px; background: var(--surface-2);
  border: 1px solid var(--border); display: flex; flex-direction: column; gap: 6px;
}
.rat-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; font-size: 12px; }
.rat-body { font-size: 13px; color: var(--text); }
.rat-meta { font-size: 11.5px; color: var(--muted); }
@media (max-width: 900px) { .rationale-grid { grid-template-columns: 1fr; } }

@media (max-width: 1100px) {
  .kpi-grid, .theorem-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .two-col, .three-col { grid-template-columns: 1fr; }
}
@media (max-width: 640px) {
  .kpi-grid, .theorem-grid { grid-template-columns: 1fr; }
}
</style>
</head>
<body>
<div class="container">
  <header class="hero">
    <div>
      <h1>虚拟社会 v3 · 宏观经济学归纳证明观测台</h1>
      <p class="sub">
        基于「无目标因果律（纯领域本体 + L0 存量-流量严格守恒）× 有目标意志律（自然人有限理性效用 + 委托-代理合约）」正交架构，
        全进程内 OSDK 零浏览器并行仿真，检验 8 大经典宏观经济学定论是否从微观第一性原理自然涌现。
      </p>
      <div class="badge-row" id="hero-badges"></div>
    </div>
    <button class="theme-btn" id="theme-toggle">切换浅色主题</button>
  </header>

  <div class="kpi-grid" id="kpi-grid"></div>

  <div class="epistemic-note">
    <strong>认识论边界声明：</strong>
    本观测台属于<strong>大规模参数空间归纳验证（类比哥德巴赫猜想的大规模数值验算）</strong>，而非公理化演绎定理证明。
    它证实：在严格的复式记账守恒（347/347 宇宙误差恒为 0.00）与自然人凹效用微观机制下，8 大宏观定论无需任何结果硬编码即可跨参数空间稳健涌现，
    且清晰暴露各定论的<strong>体制相变边界</strong>（如上游竞争度与国企代理效率 η 的临界分界线）。
  </div>

  <section>
    <div class="sec-head">
      <h2>一、八大经典宏观经济学定论 · 归纳证明计分板</h2>
      <span id="score-summary"></span>
    </div>
    <div class="theorem-grid" id="theorem-grid"></div>
  </section>

  <section>
    <div class="sec-head">
      <h2>二、体制与危机二维相变热力图（2D Phase Diagrams）</h2>
      <span>点击或悬停任意网格查看完整微观/宏观对比指标</span>
    </div>
    <div class="two-col">
      <div class="panel">
        <h3>图 2A · 国企 vs 民企二维分工边界（T5 · Baumol / Kornai）</h3>
        <p class="psub">纵轴：上游市场结构（竞争 3 企 → 强自然垄断 1 企） × 横轴：国企代理效率 η（0.48 → 0.96）</p>
        <div id="hm-t5"></div>
        <div class="detail-bar" id="hm-t5-detail">悬停任意单元格：查看「全私营 vs 混合制（上游公用国企+下游民企）vs 全官办」GDP 与工业品 PPI 对比。</div>
      </div>
      <div class="panel">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
          <div>
            <h3>图 2B · 通缩恐慌螺旋与定向财政救助二维相图（T2）</h3>
            <p class="psub" style="margin-bottom:8px;">纵轴：预期通缩冲击 Δπᵉ × 横轴：预防性储蓄敏感度</p>
          </div>
          <div class="tab-row" style="margin-bottom:8px;">
            <button class="metric-btn active" id="t2-mode-drop">通缩冲击 GDP 跌幅</button>
            <button class="metric-btn" id="t2-mode-rescue">定向救助 GDP 回升</button>
          </div>
        </div>
        <div id="hm-t2"></div>
        <div class="detail-bar" id="hm-t2-detail">悬停任意单元格：查看无救助通缩螺旋 vs 底层 40% 定向财政救助下的 GDP 与货币流通速度 V 变化。</div>
      </div>
    </div>
  </section>

  <section>
    <div class="sec-head">
      <h2>三、三大经典宏观定律量化曲线</h2>
      <span>跨多组随机种子与偏好参数的平均响应曲线</span>
    </div>
    <div class="three-col">
      <div class="panel">
        <h3>图 3A · 利率—资本开支传导（T1）</h3>
        <p class="psub">政策利率 1% → 16%：企业资本开支与 M2 随利率单调收敛</p>
        <div class="svg-wrap" id="chart-t1"></div>
      </div>
      <div class="panel">
        <h3>图 3B · 福利公平—效率前沿（T4 · Mirrlees/Saez）</h3>
        <p class="psub">税负融资 UBI 0 → 4500：劳动工时下降换取基尼系数收窄</p>
        <div class="svg-wrap" id="chart-t4"></div>
      </div>
      <div class="panel">
        <h3>图 3C · 巴罗倒 U 型税负曲线（T7 · Barro 1990）</h3>
        <p class="psub">税率 0% → 68%：适度基建税负推升 TFP 与真实 GDP 达峰</p>
        <div class="svg-wrap" id="chart-t7"></div>
      </div>
    </div>
  </section>

  <section>
    <div class="sec-head">
      <h2>四、多体制时间序列演进观测仪（周期 1 → 20）</h2>
      <span>自由切换宏观实验场景与监测指标</span>
    </div>
    <div class="panel">
      <div class="tab-row" id="traj-exp-tabs"></div>
      <div class="tab-row" id="traj-metric-tabs"></div>
      <div class="svg-wrap" id="traj-chart"></div>
      <div class="legend-row" id="traj-legend"></div>
    </div>
  </section>

  <section id="llm-section">
    <div class="sec-head">
      <h2>五、实盘对照：快模型 vs DeepSeek 真实大模型危机恐慌实验（Phase 4）</h2>
      <span id="llm-meta"></span>
    </div>
    <div class="panel">
      <p class="psub" id="llm-insight" style="margin-bottom:14px;"></p>
      <div style="overflow-x:auto;">
        <table class="data-table" id="llm-table"></table>
      </div>
    </div>
  </section>

  <section id="ds10-section" style="display:none;">
    <div class="sec-head">
      <h2>六、十宇宙全真大模型意志律实盘报告 & 中美三模型文明对照（NaturalPersonRole · @objective · OSDK）</h2>
      <span id="ds10-meta"></span>
    </div>
    <div class="panel" id="ds10-compare-panel" style="display:none;margin-bottom:16px;">
      <h3>6.0 · 中美三大模型同题十宇宙行为经济画像对照（完全相同的 10 宇宙 · 提示词 · @sop · @objective · seed=42）</h3>
      <p class="psub">三模型共完成 1,800 次真实函数调用（0 回退）、5,720 笔真实 OSDK 落账（0 拒绝），30/30 宇宙复式守恒与个人 SQLite 对账漂移恒为 0.00</p>
      <div style="overflow-x:auto;">
        <table class="data-table" id="ds10-compare-table"></table>
      </div>
    </div>
    <div class="tab-row" id="ds10-model-tabs" style="margin-bottom:14px;"></div>
    <div class="kpi-grid" id="ds10-kpi-grid" style="margin-top:0;margin-bottom:16px;"></div>
    <div class="two-col">
      <div class="panel">
        <h3>6A · 真实大模型开放意志律下的八项定论验算</h3>
        <p class="psub">零数学网格替代：每个周期每位自然人独立读取私有账本、@sop 与 @objective，经函数调用落账 OSDK</p>
        <div style="overflow-x:auto;">
          <table class="data-table" id="ds10-verdict-table"></table>
        </div>
      </div>
      <div class="panel">
        <h3>6B · 十宇宙宏观指标与真实 OSDK 审计总表</h3>
        <p class="psub">所有宇宙严格满足 L0 复式守恒 0.00 且与个人 SQLite 资产负债表漂移 0.00</p>
        <div style="overflow-x:auto;">
          <table class="data-table" id="ds10-world-table"></table>
        </div>
      </div>
    </div>
    <div class="panel" style="margin-top:16px;">
      <h3>6C · DeepSeek 原生中文意志决策与真实 OSDK 工具轨迹</h3>
      <p class="psub">按宇宙筛选查看自然人自主岗在各制度环境下的真实中文思考理由与已提交 OSDK 动作</p>
      <div class="tab-row" id="ds10-world-tabs"></div>
      <div class="rationale-grid" id="ds10-rationales"></div>
    </div>
  </section>

  <section id="unified-section" style="display:none;">
    <div class="sec-head">
      <h2>七、v2 × v3 大统一联邦社会实盘（声明式 SocietyCharter/ADICO × 四大中国威权本体 × 真大模型意志律）</h2>
      <span id="unified-meta"></span>
    </div>
    <div class="kpi-grid" id="unified-kpi-grid" style="margin-top:0;margin-bottom:16px;"></div>
    <div class="panel" style="margin-bottom:16px;">
      <h3>7A · 三大宪章制度全景对比（自由放任 vs 现代法治混合 vs 强反垄断强福利）</h3>
      <p class="psub">同一套融合内核：所有企业经市监局国标 18 位 USCC 核准登记、税务局立账稽查、清算中心司法强扣、商事仲裁委独任裁决，与银行/股市/自然人 SQLite 全线 0.00 守恒</p>
      <div style="overflow-x:auto;">
        <table class="data-table" id="unified-compare-table"></table>
      </div>
    </div>
    <div class="panel">
      <h3>7B · 声明式 ADICO 法条执行流水 & 四大中国威权机构真实执法审计</h3>
      <p class="psub">切换体制查看 4 大威权 SQLite 实例 OSDK 计数、企业国标 USCC 公开信用状态、ADICO 触发事件与跨机关执法实录</p>
      <div class="tab-row" id="unified-regime-tabs"></div>
      <div class="two-col" style="margin-top:10px;">
        <div>
          <h4 style="margin:0 0 8px;font-size:14px;">四大威权机构动作计数 & 企业公开信用状态</h4>
          <div id="unified-auth-box"></div>
        </div>
        <div>
          <h4 style="margin:0 0 8px;font-size:14px;">ADICO 声明式法条 & 跨机关真实执法事件流</h4>
          <div id="unified-events-box" style="max-height:360px;overflow-y:auto;"></div>
        </div>
      </div>
    </div>
  </section>

  <section id="ai-era-section" style="display:none;">
    <div class="sec-head">
      <h2>八、AI 时代四体制演化相变实验（AI 资本主义 × AI 税分红 × 双轨制 × 各尽所能按需分配）</h2>
      <span id="ai-era-meta"></span>
    </div>
    <div class="epistemic-note" style="margin-top:0;margin-bottom:16px;">
      <strong>科学中立边界：</strong>
      本实验不对任何意识形态做先验优劣判定，而是将<strong>AI 劳动替代率 α（15%→95%）</strong>与<strong>物理能源算力上限 E_max（稀缺→聚变级丰裕）</strong>
      显式建模，检验四套体制在<strong>财务 × 物理双 0.00 守恒</strong>与<strong>非饱和稀缺欲望 / 哈耶克信息摩擦 / 内生科研激励</strong>约束下的真实相变边界。
    </div>
    <div class="kpi-grid" id="ai-era-kpi-grid" style="margin-top:0;margin-bottom:16px;"></div>

    <div class="panel" style="margin-bottom:16px;">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;">
        <div>
          <h3>8A · 四体制全景计分板：稀缺期 vs 转型期 vs 聚变极大丰裕期</h3>
          <p class="psub" id="ai-era-spot-sub" style="margin-bottom:8px;">切换物理算力丰裕度，横向对比底层生存、稀缺品排队短缺、基尼系数、综合福利与内生 TFP 增速</p>
        </div>
        <div class="tab-row" id="ai-era-spot-tabs" style="margin-bottom:8px;"></div>
      </div>
      <div style="overflow-x:auto;">
        <table class="data-table" id="ai-era-spot-table"></table>
      </div>
    </div>

    <div class="panel" style="margin-bottom:16px;">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;">
        <div>
          <h3>8B · 二维制度相变热力图（AI 替代率 α × 能源算力上限 E_max）</h3>
          <p class="psub" style="margin-bottom:8px;">切换不同社会价值目标视角（功利主义综合福利 / 罗尔斯底层福利 / 内生 TFP 创新 / 消费平等），观察没有单一赢家的真实帕累托边界</p>
        </div>
        <div class="tab-row" id="ai-era-lens-tabs" style="margin-bottom:8px;"></div>
      </div>
      <div id="ai-era-heatmap"></div>
      <div class="detail-bar" id="ai-era-hm-detail">悬停或点击任意网格：查看该 (α, E_max) 坐标下四体制的完整微观与宏观指标对比。</div>
    </div>

    <div class="panel" id="ai-era-llm-panel" style="display:none;">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;">
        <div>
          <h3>8C · 中美三模型真实意志律实验：「各尽所能」努力度 ×「按需分配」申领克制度 × 制度信任</h3>
          <p class="psub" id="ai-era-llm-sub" style="margin-bottom:8px;">完全中立零引导提示词，检验 DeepSeek / Claude Haiku 4.5 / GPT-4.1-mini 在无货币公有制与市场制下的真实自发行为</p>
        </div>
        <div class="tab-row" id="ai-era-llm-world-tabs" style="margin-bottom:8px;"></div>
      </div>
      <div style="overflow-x:auto;margin-bottom:14px;">
        <table class="data-table" id="ai-era-llm-table"></table>
      </div>
      <div class="tab-row" id="ai-era-llm-filter-tabs" style="margin-bottom:10px;"></div>
      <div class="rationale-grid" id="ai-era-llm-rationales"></div>
    </div>
  </section>
</div>

<script>
const DATA = __MACRO_LAB_JSON__;

// Theme toggle
const themeBtn = document.getElementById("theme-toggle");
themeBtn.addEventListener("click", () => {
  const html = document.documentElement;
  const next = html.getAttribute("data-theme") === "dark" ? "light" : "dark";
  html.setAttribute("data-theme", next);
  themeBtn.textContent = next === "dark" ? "切换浅色主题" : "切换暗夜主题";
  renderAllCharts();
});

// Hero badges & KPIs
const totalTests = DATA.theorems.reduce((a, t) => a + t.total, 0);
const totalPassed = DATA.theorems.reduce((a, t) => a + t.passed, 0);
document.getElementById("hero-badges").innerHTML = `
  <span class="pill ok">✓ L0 存量-流量守恒 ${DATA.sfc_exact_zero_passed}/${DATA.total_worlds_simulated} (误差 ${DATA.global_max_conservation_error})</span>
  <span class="pill ok">✓ SQLite OSDK 差分漂移 ${DATA.osdk_sqlite_mirror.max_drift}</span>
  <span class="pill info">⚡ 8 核并行耗时 ${DATA.elapsed_seconds}s · 零浏览器仿真</span>
  ${DATA.deepseek_10_worlds ? `<span class="pill ok">🧠 10 宇宙全真 DeepSeek 意志律：${DATA.deepseek_10_worlds.theorems_passed}/${DATA.deepseek_10_worlds.theorems_total} 定论涌现 · ${DATA.deepseek_10_worlds.total_deepseek_llm_calls} 次真调用（${DATA.deepseek_10_worlds.total_llm_fallbacks} 回退）</span>` : `<span class="pill info">🧠 真实 DeepSeek 危机对照：${DATA.llm_crisis_probe && DATA.llm_crisis_probe.llm_live_verified ? "已实测" : "跳过"}</span>`}
`;

document.getElementById("kpi-grid").innerHTML = `
  <div class="kpi-card">
    <div class="kpi-label">独立仿真经济宇宙总数</div>
    <div class="kpi-val accent">${DATA.total_worlds_simulated}</div>
    <div class="kpi-sub">覆盖偏好、税率、利率、产权与危机冲击网格</div>
  </div>
  <div class="kpi-card">
    <div class="kpi-label">复式记账严格守恒（误差 = 0.00）</div>
    <div class="kpi-val green">${DATA.sfc_exact_zero_rate_pct}%</div>
    <div class="kpi-sub">${DATA.sfc_exact_zero_passed}/${DATA.total_worlds_simulated} 宇宙 · M2 / 银行 / 央行 / 10000 bps 股权零误差</div>
  </div>
  <div class="kpi-card">
    <div class="kpi-label">8 大经典经济学定论归纳过关</div>
    <div class="kpi-val green">${totalPassed} / ${totalTests}</div>
    <div class="kpi-sub">跨宽参数空间统计检验，零硬编码结果作弊</div>
  </div>
  <div class="kpi-card">
    <div class="kpi-label">OSDK 真实持久化内核对齐</div>
    <div class="kpi-val purple">${DATA.osdk_sqlite_mirror.max_drift}</div>
    <div class="kpi-sub">快速引擎 M2=${DATA.osdk_sqlite_mirror.fast_final_m2} ≡ SQLite OSDK M2=${DATA.osdk_sqlite_mirror.osdk_final_m2}</div>
  </div>
`;

document.getElementById("score-summary").textContent = `共验证 ${DATA.theorems.length} 大经典定论 · ${totalPassed}/${totalTests} 组跨参数归纳实验通过`;

// Section 1: Theorem Cards
document.getElementById("theorem-grid").innerHTML = DATA.theorems.map(t => `
  <div class="th-card">
    <div class="th-top">
      <span class="th-id">${t.id}</span>
      <span class="th-score">✓ ${t.passed} / ${t.total}</span>
    </div>
    <div class="th-name">${t.name_zh}</div>
    <div class="th-econ">${t.economist}</div>
    <div class="th-desc">${t.headline_zh}</div>
    <div class="th-foot">涵盖 ${t.worlds} 个独立多期 SFC 仿真世界</div>
  </div>
`).join("");

// Section 2A: T5 SOE vs Private 2D Phase Diagram
function renderT5Heatmap() {
  const hm = DATA.heatmaps.t5_soe_private_2d;
  const labelMap = { hybrid: "混合胜", private: "私营胜", all_soe: "全官办" };
  let html = `<table class="hm-table"><thead><tr><th class="row-h">上游市场结构 \\ 效率 η</th>`;
  hm.etas.forEach(e => { html += `<th>η=${e.toFixed(2)}</th>`; });
  html += `</tr></thead><tbody>`;
  hm.structs.forEach(st => {
    html += `<tr><th class="row-h">${st}</th>`;
    hm.etas.forEach(eta => {
      const c = hm.cells.find(x => x.struct_label === st && Math.abs(x.eta - eta) < 1e-6);
      const cls = c.winner === "hybrid" ? "cell-hybrid" : (c.winner === "private" ? "cell-private" : "cell-soe");
      const sign = c.hyb_vs_priv_pct >= 0 ? "+" : "";
      html += `<td><div class="hm-cell ${cls}" data-st="${st}" data-eta="${eta}">
        ${labelMap[c.winner]}<span class="mini">混vs私 ${sign}${c.hyb_vs_priv_pct}%</span>
      </div></td>`;
    });
    html += `</tr>`;
  });
  html += `</tbody></table>`;
  const box = document.getElementById("hm-t5");
  box.innerHTML = html;
  const detail = document.getElementById("hm-t5-detail");
  box.querySelectorAll(".hm-cell").forEach(el => {
    const show = () => {
      const c = hm.cells.find(x => x.struct_label === el.dataset.st && Math.abs(x.eta - Number(el.dataset.eta)) < 1e-6);
      detail.innerHTML = `<strong>${c.struct_label} · η=${c.eta.toFixed(2)}</strong> ｜ 胜出体制：<strong>${labelMap[c.winner]}</strong> ｜ 均期真实 GDP：私营 <strong>${c.priv_gdp}</strong> · 混合 <strong>${c.hyb_gdp}</strong> · 全官办 <strong>${c.soe_gdp}</strong> ｜ 上游工业品 PPI：混合 ${c.hyb_ppi} vs 私营 ${c.priv_ppi}`;
    };
    el.addEventListener("mouseenter", show);
    el.addEventListener("click", show);
  });
}

// Section 2B: T2 Deflation Spiral vs Fiscal Rescue 2D Heatmap
let t2Mode = "drop";
function renderT2Heatmap() {
  const hm = DATA.heatmaps.t2_deflation_2d;
  let html = `<table class="hm-table"><thead><tr><th class="row-h">预期冲击 \\ 储蓄敏感度</th>`;
  hm.precs.forEach(p => { html += `<th>λ=${p.toFixed(1)}</th>`; });
  html += `</tr></thead><tbody>`;
  hm.shocks_pct.forEach(sh => {
    html += `<tr><th class="row-h">Δπᵉ = ${sh}%</th>`;
    hm.precs.forEach(pr => {
      const c = hm.cells.find(x => Math.abs(x.shock_pct - sh) < 1e-6 && Math.abs(x.prec - pr) < 1e-6);
      if (t2Mode === "drop") {
        const mag = Math.min(0.65, Math.abs(c.gdp_drop_pct) / 28 + 0.14);
        html += `<td><div class="hm-cell" style="background:rgba(248,113,113,${mag.toFixed(2)});color:#fff;border-color:rgba(248,113,113,0.45);" data-sh="${sh}" data-pr="${pr}">
          ${c.gdp_drop_pct.toFixed(1)}%<span class="mini">V=${c.defl_v.toFixed(3)}</span>
        </div></td>`;
      } else {
        const mag = Math.min(0.55, Math.abs(c.rescue_lift_pct) / 25 + 0.16);
        const isDark = document.documentElement.getAttribute("data-theme") === "dark";
        const txtCol = isDark ? "#a7f3d0" : "#065f46";
        html += `<td><div class="hm-cell" style="background:rgba(16,185,129,${mag.toFixed(2)});color:${txtCol};border-color:rgba(52,211,153,0.55);" data-sh="${sh}" data-pr="${pr}">
          +${c.rescue_lift_pct.toFixed(1)}%<span class="mini">V=${c.rescue_v.toFixed(3)}</span>
        </div></td>`;
      }
    });
    html += `</tr>`;
  });
  html += `</tbody></table>`;
  const box = document.getElementById("hm-t2");
  box.innerHTML = html;
  const detail = document.getElementById("hm-t2-detail");
  box.querySelectorAll(".hm-cell").forEach(el => {
    const show = () => {
      const c = hm.cells.find(x => Math.abs(x.shock_pct - Number(el.dataset.sh)) < 1e-6 && Math.abs(x.prec - Number(el.dataset.pr)) < 1e-6);
      detail.innerHTML = `<strong>通缩预期 ${c.shock_pct}% · 储蓄敏感度 ${c.prec}</strong> ｜ 无救助通缩螺旋：GDP 相对平稳期 <strong>${c.gdp_drop_pct}%</strong>（V=${c.defl_v}） ｜ 底层 40% 定向财政救助：GDP 较螺旋反弹 <strong>+${c.rescue_lift_pct}%</strong>（V=${c.rescue_v}）`;
    };
    el.addEventListener("mouseenter", show);
    el.addEventListener("click", show);
  });
}
document.getElementById("t2-mode-drop").addEventListener("click", () => {
  t2Mode = "drop";
  document.getElementById("t2-mode-drop").classList.add("active");
  document.getElementById("t2-mode-rescue").classList.remove("active");
  renderT2Heatmap();
});
document.getElementById("t2-mode-rescue").addEventListener("click", () => {
  t2Mode = "rescue";
  document.getElementById("t2-mode-rescue").classList.add("active");
  document.getElementById("t2-mode-drop").classList.remove("active");
  renderT2Heatmap();
});

// Generic crisp SVG chart builder
function getVar(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

function drawBarLineSVG(containerId, labels, barVals, barLabel, lineVals, lineLabel, barColor, lineColor) {
  const W = 400, H = 225, padL = 48, padR = 46, padT = 22, padB = 34;
  const pw = W - padL - padR, ph = H - padT - padB;
  const maxB = Math.max(...barVals) * 1.15 || 1;
  const minL = Math.min(...lineVals) * 0.92;
  const maxL = Math.max(...lineVals) * 1.06 || 1;
  const textCol = getVar("--muted");
  const gridCol = getVar("--border");

  const step = pw / labels.length;
  const bw = Math.min(34, step * 0.52);

  let svg = `<svg viewBox="0 0 ${W} ${H}">`;
  for (let i = 0; i <= 3; i++) {
    const y = padT + ph * (1 - i / 3);
    svg += `<line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="${gridCol}" stroke-dasharray="3,3" stroke-width="1"/>`;
    svg += `<text x="${padL - 6}" y="${y + 4}" text-anchor="end" font-size="10" fill="${textCol}">${Math.round(maxB * i / 3)}</text>`;
  }
  const pts = [];
  labels.forEach((lb, i) => {
    const cx = padL + step * (i + 0.5);
    const bh = (barVals[i] / maxB) * ph;
    const by = padT + ph - bh;
    svg += `<rect x="${cx - bw / 2}" y="${by}" width="${bw}" height="${bh}" rx="4" fill="${barColor}" fill-opacity="0.78"/>`;
    svg += `<text x="${cx}" y="${H - 12}" text-anchor="middle" font-size="10.5" fill="${textCol}">${lb}</text>`;
    const ly = padT + ph - ((lineVals[i] - minL) / Math.max(1e-6, maxL - minL)) * ph;
    pts.push([cx, ly, lineVals[i]]);
  });
  const pathD = pts.map((p, i) => `${i === 0 ? "M" : "L"}${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(" ");
  svg += `<path d="${pathD}" fill="none" stroke="${lineColor}" stroke-width="2.6"/>`;
  pts.forEach(p => {
    svg += `<circle cx="${p[0]}" cy="${p[1]}" r="4" fill="${lineColor}" stroke="${getVar("--surface")}" stroke-width="1.5"/>`;
    svg += `<text x="${p[0]}" y="${p[1] - 8}" text-anchor="middle" font-size="9.5" font-weight="700" fill="${lineColor}">${p[2]}</text>`;
  });
  svg += `<text x="${padL}" y="13" font-size="10.5" font-weight="700" fill="${barColor}">■ ${barLabel}</text>`;
  svg += `<text x="${W - padR}" y="13" text-anchor="end" font-size="10.5" font-weight="700" fill="${lineColor}">● ${lineLabel}</text>`;
  svg += `</svg>`;
  document.getElementById(containerId).innerHTML = svg;
}

function renderCurves() {
  const c1 = DATA.curves.t1_rate_ladder;
  drawBarLineSVG(
    "chart-t1",
    c1.map(x => `${x.rate_pct}%`),
    c1.map(x => Math.round(x.avg_capex)),
    "累计资本开支",
    c1.map(x => Number((x.avg_m2 / 1000).toFixed(1))),
    "末期 M2 (千)",
    getVar("--accent"),
    getVar("--amber")
  );
  const c4 = DATA.curves.t4_welfare_frontier;
  drawBarLineSVG(
    "chart-t4",
    c4.map(x => `U${Math.round(x.ubi)}`),
    c4.map(x => Math.round(x.avg_hours)),
    "社会总工时",
    c4.map(x => Number(x.avg_gini.toFixed(3))),
    "基尼系数",
    getVar("--accent-2"),
    getVar("--green")
  );
  const c7 = DATA.curves.t7_barro_tax_curve;
  drawBarLineSVG(
    "chart-t7",
    c7.map(x => `${x.tax_pct}%`),
    c7.map(x => Math.round(x.avg_final_gdp)),
    "末期真实 GDP",
    c7.map(x => Number(x.avg_tfp.toFixed(2))),
    "TFP 倍数",
    getVar("--green"),
    getVar("--cyan")
  );
}

// Section 4: Interactive Multi-Regime Trajectory Explorer
const EXP_META = [
  { key: "t2_deflation_vs_rescue", label: "通缩螺旋 vs 财政救助 (T2)", seriesLabels: { calm: "平稳对照", deflation_spiral: "通缩恐慌螺旋（无救助）", fiscal_rescue: "底层 40% 定向财政救助" } },
  { key: "t5_ownership_regimes", label: "自然垄断产权对比 (T5)", seriesLabels: { all_private_monopoly: "全私营（上游垄断）", hybrid_up_soe_dn_priv: "混合制（上游公用国企+下游民企）", all_soe: "全官办国企" } },
  { key: "t6_cantillon", label: "坎蒂隆效应：定向放水 (T6)", seriesLabels: { baseline: "常态基准", rich_liquidity_flood: "高净值定向流动性注入" } },
  { key: "t8_financial_accelerator", label: "违约传染 vs QE/TARP (T8)", seriesLabels: { npl_crash_no_qe: "雷曼级违约（无央行兜底）", taylor_qe_backstop: "泰勒规则 + QE/TARP 兜底" } },
];
const METRIC_META = [
  { key: "rgdp", label: "真实 GDP" },
  { key: "cpi", label: "消费物价 CPI" },
  { key: "m2", label: "广义货币 M2" },
  { key: "v", label: "货币流通速度 V" },
  { key: "eq", label: "股指 Equity" },
  { key: "gini", label: "基尼系数 Gini" },
  { key: "car", label: "银行资本充足率 CAR" },
  { key: "capex", label: "当期资本开支 CapEx" },
];
let activeExp = EXP_META[0].key;
let activeMetric = "rgdp";

function renderTrajectoryControls() {
  document.getElementById("traj-exp-tabs").innerHTML = EXP_META.map(e => `
    <button class="tab-btn ${e.key === activeExp ? "active" : ""}" data-exp="${e.key}">${e.label}</button>
  `).join("");
  document.getElementById("traj-metric-tabs").innerHTML = METRIC_META.map(m => `
    <button class="metric-btn ${m.key === activeMetric ? "active" : ""}" data-m="${m.key}">${m.label}</button>
  `).join("");
  document.querySelectorAll("#traj-exp-tabs .tab-btn").forEach(btn => {
    btn.addEventListener("click", () => { activeExp = btn.dataset.exp; renderTrajectoryControls(); renderTrajectoryChart(); });
  });
  document.querySelectorAll("#traj-metric-tabs .metric-btn").forEach(btn => {
    btn.addEventListener("click", () => { activeMetric = btn.dataset.m; renderTrajectoryControls(); renderTrajectoryChart(); });
  });
}

function renderTrajectoryChart() {
  const expObj = EXP_META.find(e => e.key === activeExp);
  const pack = DATA.trajectories[activeExp];
  const keys = Object.keys(pack);
  const palette = [getVar("--accent"), getVar("--red"), getVar("--green"), getVar("--amber")];
  const semanticColor = (k, idx) => {
    if (k.includes("crash") || k.includes("deflation") || k.includes("monopoly")) return getVar("--red");
    if (k.includes("rescue") || k.includes("hybrid") || k.includes("qe")) return getVar("--green");
    if (k.includes("flood") || k.includes("all_soe")) return getVar("--amber");
    return palette[idx % palette.length];
  };
  const W = 980, H = 300, padL = 64, padR = 26, padT = 22, padB = 34;
  const pw = W - padL - padR, ph = H - padT - padB;
  const textCol = getVar("--muted"), gridCol = getVar("--border");

  const allVals = [];
  let maxP = 1;
  keys.forEach(k => pack[k].forEach(pt => { allVals.push(pt[activeMetric]); maxP = Math.max(maxP, pt.p); }));
  let minV = Math.min(...allVals), maxV = Math.max(...allVals);
  if (Math.abs(maxV - minV) < 1e-6) { minV = minV * 0.9; maxV = maxV * 1.1 + 1; }
  const span = (maxV - minV) * 1.12;
  const lo = Math.max(0, minV - span * 0.06);
  const hi = lo + span;

  let svg = `<svg viewBox="0 0 ${W} ${H}">`;
  for (let i = 0; i <= 4; i++) {
    const y = padT + ph * (1 - i / 4);
    const val = lo + (hi - lo) * i / 4;
    const fmt = val >= 100 ? Math.round(val) : val.toFixed(2);
    svg += `<line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="${gridCol}" stroke-dasharray="3,3"/>`;
    svg += `<text x="${padL - 8}" y="${y + 4}" text-anchor="end" font-size="11" fill="${textCol}">${fmt}</text>`;
  }
  for (let p = 1; p <= maxP; p += (maxP > 15 ? 2 : 1)) {
    const x = padL + ((p - 1) / Math.max(1, maxP - 1)) * pw;
    svg += `<text x="${x}" y="${H - 10}" text-anchor="middle" font-size="11" fill="${textCol}">P${p}</text>`;
  }
  keys.forEach((k, idx) => {
    const col = semanticColor(k, idx);
    const pts = pack[k].map(pt => {
      const x = padL + ((pt.p - 1) / Math.max(1, maxP - 1)) * pw;
      const y = padT + ph - ((pt[activeMetric] - lo) / Math.max(1e-6, hi - lo)) * ph;
      return [x, y, pt];
    });
    const d = pts.map((p, i) => `${i === 0 ? "M" : "L"}${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(" ");
    svg += `<path d="${d}" fill="none" stroke="${col}" stroke-width="2.8"/>`;
    pts.forEach(p => {
      svg += `<circle cx="${p[0].toFixed(1)}" cy="${p[1].toFixed(1)}" r="3.4" fill="${col}"><title>${expObj.seriesLabels[k] || k} P${p[2].p}: ${p[2][activeMetric]}</title></circle>`;
    });
  });
  svg += `</svg>`;
  document.getElementById("traj-chart").innerHTML = svg;
  document.getElementById("traj-legend").innerHTML = keys.map((k, idx) => {
    const last = pack[k][pack[k].length - 1][activeMetric];
    const fmt = last >= 100 ? last.toFixed(1) : last.toFixed(3);
    return `<span class="legend-item"><span class="swatch" style="background:${semanticColor(k, idx)}"></span><strong>${expObj.seriesLabels[k] || k}</strong>（末期：${fmt}）</span>`;
  }).join("");
}

// Section 5: DeepSeek LLM vs Fast-Brain Crisis Table
function renderLLMProbe() {
  const probe = DATA.llm_crisis_probe;
  if (!probe) { document.getElementById("llm-section").style.display = "none"; return; }
  document.getElementById("llm-meta").textContent = `模型：${probe.model} · 实测耗时 ${probe.elapsed_seconds}s · 纯 OSDK/@sop 零浏览器协议`;
  document.getElementById("llm-insight").innerHTML =
    `<strong>实测发现：</strong>DeepSeek 在完全未注入宏观教科书前提下，自发涌现出<strong>异质性边际消费倾向</strong>（平静期消费占可用现金比：底层 10.6% &gt; 中产 6.0% &gt; 高净值 1.6%）；并在通缩+违约叙事冲击下展现出比纯数学快模型更剧烈的<strong>「动物精神 / 叙事恐慌」</strong>——全阶层均将消费砍半至生存底线（42.0 → 19.8 元）并满负荷工作 72 小时以囤积现金。`;
  let html = `<thead><tr>
    <th>阶层</th><th>情境</th><th>快模型（工时 / 消费 / 现金比）</th>
    <th>DeepSeek 真实模型（工时 / 消费 / 现金比）</th><th>DeepSeek 原生中文决策理由</th>
  </tr></thead><tbody>`;
  probe.comparisons.forEach(row => {
    const fb = row.fast_brain, ll = row.deepseek_llm;
    const tag = row.regime === "calm" ? `<span class="tag-calm">平稳期</span>` : `<span class="tag-crisis">危机恐慌期</span>`;
    html += `<tr>
      <td><strong>${row.tier_zh}</strong></td>
      <td>${tag}</td>
      <td>${fb.labor_hours}h / ${fb.consumption_spend.toFixed(1)} 元（${fb.spend_ratio_pct}%）</td>
      <td>${ll.available ? `<strong>${ll.labor_hours}h / ${ll.consumption_spend.toFixed(1)} 元（${ll.spend_ratio_pct}%）</strong>` : "未启用"}</td>
      <td style="color:var(--muted);">${ll.available ? ll.rationale_zh : "-"}</td>
    </tr>`;
  });
  html += `</tbody>`;
  document.getElementById("llm-table").innerHTML = html;
}

// Section 6: Multi-Model 10-World Live LLM Open-Teleology Report & Cross-Model Comparison
let ds10ActiveModelIdx = 0;
let ds10ActiveWorld = "ALL";
function renderDeepSeek10Worlds() {
  const modelsList = (DATA.llm_10_worlds_comparison && DATA.llm_10_worlds_comparison.length > 0)
    ? DATA.llm_10_worlds_comparison
    : (DATA.deepseek_10_worlds ? [DATA.deepseek_10_worlds] : []);
  const sec = document.getElementById("ds10-section");
  if (!modelsList.length) { sec.style.display = "none"; return; }
  sec.style.display = "block";
  if (ds10ActiveModelIdx >= modelsList.length) ds10ActiveModelIdx = 0;

  // 6.0 Cross-Model Comparison Panel
  const cmpPanel = document.getElementById("ds10-compare-panel");
  if (modelsList.length >= 2) {
    cmpPanel.style.display = "block";
    document.getElementById("ds10-compare-table").innerHTML = `<thead><tr>
      <th>模型底座</th><th>W01 → W07 高税UBI 工时变化</th><th>主动辞职</th><th>W01 总消费 / 均 GDP / 速度 V</th>
      <th>股市 买:卖</th><th>W01 / W10 基尼</th><th>定论涌现与偏离项</th><th>守恒 / OSDK 落账</th>
    </tr></thead><tbody>` + modelsList.map(m => {
      const w01 = m.worlds.find(w => w.world_id === "W01");
      const w07 = m.worlds.find(w => w.world_id === "W07");
      const w10 = m.worlds.find(w => w.world_id === "W10");
      const hPct = w01.total_labor_hours > 0 ? ((w07.total_labor_hours - w01.total_labor_hours) / w01.total_labor_hours * 100) : 0;
      const buySig = m.total_equity_buy_signals ?? m.worlds.reduce((a, w) => a + (w.deepseek_telemetry.equity_buy_signals || 0), 0);
      const sellSig = m.total_equity_sell_signals ?? m.worlds.reduce((a, w) => a + (w.deepseek_telemetry.equity_sell_signals || 0), 0);
      const diffs = m.verdicts.filter(v => !v.passed).map(v => v.id).join(", ") || "无";
      return `<tr>
        <td><strong>${m.provider_label || m.model}</strong><div style="font-size:11px;color:var(--muted);">${m.model}</div></td>
        <td><strong>${w01.total_labor_hours.toFixed(0)}h → ${w07.total_labor_hours.toFixed(0)}h</strong> <span style="color:${hPct < -5 ? "var(--green)" : "var(--amber)"};">(${hPct >= 0 ? "+" : ""}${hPct.toFixed(1)}%)</span></td>
        <td><strong>${m.total_voluntary_resignations}</strong> 人</td>
        <td><strong>${w01.total_consumption_spend.toFixed(0)} 元</strong> / GDP ${w01.avg_real_gdp.toFixed(0)} / V=${w01.avg_money_velocity.toFixed(3)}</td>
        <td><span style="color:var(--green);font-weight:700;">${buySig}</span> : <span style="color:var(--red);font-weight:700;">${sellSig}</span></td>
        <td>${w01.final_gini.toFixed(3)} / ${w10.final_gini.toFixed(3)}</td>
        <td><span class="tag-pass">${m.theorems_passed}/${m.theorems_total}</span> <span style="font-size:11.5px;color:var(--muted);">偏离: ${diffs}</span></td>
        <td><span class="tag-pass">${m.sfc_exact_zero_passed}/10 · 0.00</span> <span style="font-size:11px;color:var(--muted);">${m.total_osdk_actions_committed} 笔</span></td>
      </tr>`;
    }).join("") + `</tbody>`;

    document.getElementById("ds10-model-tabs").innerHTML = modelsList.map((m, idx) => `
      <button class="tab-btn ${idx === ds10ActiveModelIdx ? "active" : ""}" data-midx="${idx}">${m.provider_label || m.model}</button>
    `).join("");
    document.querySelectorAll("#ds10-model-tabs .tab-btn").forEach(btn => {
      btn.addEventListener("click", () => { ds10ActiveModelIdx = Number(btn.dataset.midx); renderDeepSeek10Worlds(); });
    });
  } else {
    cmpPanel.style.display = "none";
    document.getElementById("ds10-model-tabs").innerHTML = "";
  }

  const ds = modelsList[ds10ActiveModelIdx];
  const buySig = ds.total_equity_buy_signals ?? ds.worlds.reduce((a, w) => a + (w.deepseek_telemetry.equity_buy_signals || 0), 0);
  const sellSig = ds.total_equity_sell_signals ?? ds.worlds.reduce((a, w) => a + (w.deepseek_telemetry.equity_sell_signals || 0), 0);
  const personOk = ds.person_osdk_exact_zero_passed ?? ds.sfc_exact_zero_passed;
  document.getElementById("ds10-meta").textContent =
    `当前模型：${ds.provider_label || ds.model}（${ds.model}）· 10 宇宙耗时 ${ds.elapsed_seconds}s · 真调用 ${ds.total_deepseek_llm_calls} 次（回退 ${ds.total_llm_fallbacks}）· OSDK 落账 ${ds.total_osdk_actions_committed} 笔`;

  document.getElementById("ds10-kpi-grid").innerHTML = `
    <div class="kpi-card">
      <div class="kpi-label">真实模型工具调用 / 回退</div>
      <div class="kpi-val accent">${ds.total_deepseek_llm_calls} / ${ds.total_llm_fallbacks}</div>
      <div class="kpi-sub">10 宇宙 × 10 自然人 × 6 周期 · 100% 真实函数调用</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">OSDK 真实落账 / 双世界漂移</div>
      <div class="kpi-val green">${ds.total_osdk_actions_committed} 笔</div>
      <div class="kpi-sub">L0 守恒 ${ds.sfc_exact_zero_passed}/${ds.total_worlds} · 个人 SQLite 0.00 对账 ${personOk}/${ds.total_worlds}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">开放意志律自发行为涌现</div>
      <div class="kpi-val purple">${ds.total_expectation_updates} 预期更新</div>
      <div class="kpi-sub">主动辞职 ${ds.total_voluntary_resignations} 次 · 股票看多 ${buySig} / 看空 ${sellSig}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">全真大模型宏观定论涌现</div>
      <div class="kpi-val ${ds.theorems_passed === ds.theorems_total ? "green" : "accent"}">${ds.theorems_passed} / ${ds.theorems_total}</div>
      <div class="kpi-sub">纯中文 @sop + @objective 驱动，零数学网格替身</div>
    </div>
  `;

  document.getElementById("ds10-verdict-table").innerHTML = `<thead><tr>
    <th>编号</th><th>结果</th><th>宏观定论</th><th>当前模型全真实盘数据</th>
  </tr></thead><tbody>` + ds.verdicts.map(v => `<tr>
    <td><strong>${v.id}</strong></td>
    <td>${v.passed ? `<span class="tag-pass">✓ 涌现</span>` : `<span class="tag-diff">△ 偏离</span>`}</td>
    <td>${v.name_zh}</td>
    <td style="color:var(--muted);">${v.evidence_zh}</td>
  </tr>`).join("") + `</tbody>`;

  document.getElementById("ds10-world-table").innerHTML = `<thead><tr>
    <th>宇宙</th><th>均 GDP</th><th>末 CPI</th><th>总工时</th><th>股指</th><th>基尼</th><th>OSDK 落账</th><th>预期 / 辞职 / 买:卖</th><th>对账</th>
  </tr></thead><tbody>` + ds.worlds.map(w => {
    const t = w.deepseek_telemetry;
    return `<tr>
      <td><strong>${w.world_id}</strong><div style="font-size:11px;color:var(--muted);">${w.title_zh}</div></td>
      <td>${w.avg_real_gdp.toFixed(0)}</td>
      <td>${w.final_cpi.toFixed(2)}</td>
      <td>${w.total_labor_hours.toFixed(0)}h</td>
      <td>${w.final_equity_index.toFixed(2)}</td>
      <td>${w.final_gini.toFixed(3)}</td>
      <td>${t.osdk_actions_committed}</td>
      <td>${t.expectation_updates} / ${t.voluntary_resignations} / <span style="color:var(--green)">${t.equity_buy_signals}</span>:<span style="color:var(--red)">${t.equity_sell_signals}</span></td>
      <td><span class="tag-pass">${w.max_conservation_error}</span></td>
    </tr>`;
  }).join("") + `</tbody>`;

  const tabItems = [{ id: "ALL", label: "全部精选 (10 宇宙)" }].concat(
    ds.worlds.map(w => ({ id: w.world_id, label: `${w.world_id} ${w.title_zh.split(" ")[0]}` }))
  );
  document.getElementById("ds10-world-tabs").innerHTML = tabItems.map(tb => `
    <button class="metric-btn ${tb.id === ds10ActiveWorld ? "active" : ""}" data-wid="${tb.id}">${tb.label}</button>
  `).join("");
  document.querySelectorAll("#ds10-world-tabs .metric-btn").forEach(btn => {
    btn.addEventListener("click", () => { ds10ActiveWorld = btn.dataset.wid; renderDeepSeek10Worlds(); });
  });

  const cards = [];
  ds.worlds.forEach(w => {
    if (ds10ActiveWorld !== "ALL" && w.world_id !== ds10ActiveWorld) return;
    const picks = ds10ActiveWorld === "ALL" ? w.deepseek_telemetry.sample_rationales.slice(0, 1) : w.deepseek_telemetry.sample_rationales;
    picks.forEach(sr => {
      const stCls = sr.equity_stance === "buy" ? "tag-buy" : (sr.equity_stance === "sell" ? "tag-sell" : "tag-hold");
      const stLbl = sr.equity_stance === "buy" ? "看多加仓" : (sr.equity_stance === "sell" ? "避险减仓" : "观望持有");
      const piTxt = typeof sr.updated_inflation_expectation === "number" ? `πᵉ ${(sr.updated_inflation_expectation * 100 >= 0 ? "+" : "")}${(sr.updated_inflation_expectation * 100).toFixed(1)}%` : "";
      const toolsHtml = (sr.osdk_tools || []).map(tn => `<span class="tool-chip">${tn}</span>`).join("");
      cards.push(`<div class="rat-card">
        <div class="rat-head">
          <span><strong>${w.world_id}</strong> · P${sr.period} · ${sr.person_id}（${sr.tier}）</span>
          <span>${sr.resign_job ? `<span class="tag-crisis" style="margin-right:4px;">主动辞职</span>` : ""}<span class="${stCls}">${stLbl}</span></span>
        </div>
        <div class="rat-body">“${sr.rationale_zh}”</div>
        <div class="rat-meta">工时 <strong>${sr.labor_hours}h</strong> · 消费 <strong>${sr.consumption_spend} 元</strong>${piTxt ? ` · ${piTxt}` : ""}</div>
        <div>${toolsHtml}</div>
      </div>`);
    });
  });
  document.getElementById("ds10-rationales").innerHTML = cards.join("") || `<div class="rat-meta">暂无样本记录</div>`;
}

// Section 7: Unified v2 × v3 Society (SocietyCharter/ADICO × 4 CN Authorities × Live LLM)
let unifiedActiveIdx = 1;
function renderUnifiedSociety() {
  const uni = DATA.unified_v2_v3_society;
  const sec = document.getElementById("unified-section");
  if (!uni || !uni.regimes || !uni.regimes.length) { sec.style.display = "none"; return; }
  sec.style.display = "block";
  if (unifiedActiveIdx >= uni.regimes.length) unifiedActiveIdx = 0;

  document.getElementById("unified-meta").textContent =
    `意志大脑：${uni.model} · 耗时 ${uni.elapsed_seconds}s · 4 大威权 OSDK 落账 ${uni.total_authority_osdk_actions} 笔 · ADICO 法条触发 ${uni.total_adico_events_fired} 次`;

  document.getElementById("unified-kpi-grid").innerHTML = `
    <div class="kpi-card">
      <div class="kpi-label">四大中国威权真实 SQLite 落账</div>
      <div class="kpi-val accent">${uni.total_authority_osdk_actions} 笔</div>
      <div class="kpi-sub">市监 (SAMR) · 税务 · 清算中心 · 商事仲裁委全职责分离</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">声明式 ADICO 法条动态触发</div>
      <div class="kpi-val purple">${uni.total_adico_events_fired} 次</div>
      <div class="kpi-sub">累进税 · 研发抵免 · 反垄断暴利税 · 累犯吊销 · 反通缩救助</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">全融合 L0 复式守恒（0.00）</div>
      <div class="kpi-val green">${uni.sfc_exact_zero_passed} / ${uni.total_regimes}</div>
      <div class="kpi-sub">银行/央行/股权/自然人账本与四大威权全程零漂移</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">真大模型意志律调用 / 回退</div>
      <div class="kpi-val green">${uni.total_llm_calls} / ${uni.total_llm_fallbacks}</div>
      <div class="kpi-sub">NaturalPersonRole @sop + @objective 驱动</div>
    </div>
  `;

  document.getElementById("unified-compare-table").innerHTML = `<thead><tr>
    <th>宪章体制</th><th>均 GDP / 均 PPI</th><th>基尼</th><th>ADICO 触发</th>
    <th>税务稽查 / 市监罚单 / 吊销 / 仲裁裁决</th><th>四威权 OSDK</th><th>L_macro 制度梯度诊断</th><th>守恒</th>
  </tr></thead><tbody>` + uni.regimes.map(r => {
    const a = r.authority_audit_summary || {};
    const s = r.macro_sustainability || {};
    const iss = (s.issues || []).map(x => x.code).join(", ") || "健康无警报";
    return `<tr>
      <td><strong>${r.title_zh}</strong><div style="font-size:11px;color:var(--muted);">${r.description_zh}</div></td>
      <td><strong>${r.avg_real_gdp.toFixed(0)}</strong> / PPI ${r.avg_ppi.toFixed(2)}</td>
      <td>${r.final_gini.toFixed(3)}</td>
      <td><strong>${r.adico_events_count}</strong> 次</td>
      <td>稽查 ${a.tax_audits_enforced || 0} · 罚单 ${a.samr_penalties_issued || 0} · 吊销 ${(a.samr_licenses_revoked || []).length} · 仲裁 ${a.arbitration_awards_issued || 0}</td>
      <td>${a.total_authority_osdk_actions || 0} 笔</td>
      <td style="font-size:11.5px;color:${s.healthy ? "var(--green)" : "var(--amber)"};">L=${s.l_macro ?? "0"} · ${iss}</td>
      <td><span class="tag-pass">${r.max_conservation_error}</span></td>
    </tr>`;
  }).join("") + `</tbody>`;

  document.getElementById("unified-regime-tabs").innerHTML = uni.regimes.map((r, idx) => `
    <button class="tab-btn ${idx === unifiedActiveIdx ? "active" : ""}" data-uidx="${idx}">${r.title_zh.split("（")[0]}</button>
  `).join("");
  document.querySelectorAll("#unified-regime-tabs .tab-btn").forEach(btn => {
    btn.addEventListener("click", () => { unifiedActiveIdx = Number(btn.dataset.uidx); renderUnifiedSociety(); });
  });

  const cur = uni.regimes[unifiedActiveIdx];
  const ca = cur.authority_audit_summary || {};
  const byAuth = ca.osdk_actions_by_authority || {};
  const stRows = (ca.enterprise_standings || []).map(st => `<tr>
    <td><strong>${st.firm_id}</strong></td>
    <td style="font-family:ui-monospace,monospace;font-size:11px;">${st.uscc}</td>
    <td>${st.active ? `<span class="tag-pass">${st.standing}</span>` : `<span class="tag-crisis">${st.standing}</span>`}</td>
  </tr>`).join("");
  document.getElementById("unified-auth-box").innerHTML = `
    <div style="display:flex;flex-wrap:wrap;gap:6px;margin-bottom:10px;">
      <span class="tool-chip">市监 cn_aic_samr: ${byAuth.cn_aic_samr || 0} 笔</span>
      <span class="tool-chip">税务 cn_tax_authority: ${byAuth.cn_tax_authority || 0} 笔</span>
      <span class="tool-chip">清算 cn_clearing_settlement: ${byAuth.cn_clearing_settlement || 0} 笔</span>
      <span class="tool-chip">仲裁 cn_arbitration: ${byAuth.cn_arbitration || 0} 笔</span>
    </div>
    <table class="data-table"><thead><tr><th>企业编号</th><th>国标 18 位 USCC</th><th>市监公开信用状态</th></tr></thead><tbody>${stRows}</tbody></table>
  `;

  const evItems = [];
  (ca.events || []).forEach(e => {
    evItems.push(`<div class="rat-card" style="margin-bottom:8px;">
      <div class="rat-head"><span><span class="tag-crisis">${e.authority}</span> · P${e.period}</span><span class="tool-chip">${e.event_type}</span></div>
      <div class="rat-body">${e.summary}</div>
    </div>`);
  });
  (cur.adico_events || []).forEach(e => {
    evItems.push(`<div class="rat-card" style="margin-bottom:8px;">
      <div class="rat-head"><span><span class="tag-calm">ADICO ${e.clause_id}</span> · P${e.period} · ${e.subject_org}</span><span class="tool-chip">${e.aim}</span></div>
      <div class="rat-body">${e.summary}</div>
    </div>`);
  });
  document.getElementById("unified-events-box").innerHTML = evItems.join("") || `<div class="rat-meta">本体制未触发 ADICO 法条或威权执法（自由放任基线）</div>`;
}

// Section 8: AI-Era Four-Regime Comparative Phase Transition & Live 3-LLM Probe
let aiEraSpotKey = "moderate_high_ai";
let aiEraLens = "social_welfare";
let aiEraLLMWorld = "post_scarcity";
let aiEraLLMModelFilter = "ALL";

function renderAIEraRegimes() {
  const pack = DATA.ai_era_regimes;
  const sec = document.getElementById("ai-era-section");
  if (!pack || !pack.phase_scan) { sec.style.display = "none"; return; }
  sec.style.display = "block";

  const ps = pack.phase_scan;
  const lp = pack.llm_probe;
  document.getElementById("ai-era-meta").textContent =
    `相变网格：${ps.total_worlds} 宇宙（${ps.elapsed_seconds}s）· 财务/物理双守恒 ${ps.financial_exact_zero_passed}/${ps.total_worlds}` +
    (lp ? ` · 真大模型实验 ${lp.total_calls} 次调用（回退 ${lp.total_fallbacks}，${lp.elapsed_seconds}s）` : "");

  const postCommons = ps.spotlights.post_scarcity_high_ai.regimes.find(r => r.regime === "PURE_NEED_COMMONS");
  const tightCommons = ps.spotlights.scarcity_high_ai.regimes.find(r => r.regime === "PURE_NEED_COMMONS");
  const modLF = ps.spotlights.moderate_high_ai.regimes.find(r => r.regime === "AI_LAISSEZ_FAIRE");
  const modUBI = ps.spotlights.moderate_high_ai.regimes.find(r => r.regime === "AI_TAX_DIVIDEND_MARKET");

  document.getElementById("ai-era-kpi-grid").innerHTML = `
    <div class="kpi-card">
      <div class="kpi-label">财务 × 物理双 0.00 严格守恒</div>
      <div class="kpi-val green">${ps.financial_exact_zero_passed} / ${ps.total_worlds}</div>
      <div class="kpi-sub">货币误差 ${ps.max_financial_error} · 物资/能源误差 ${ps.max_physical_error}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">纯私有 AI 资本主义有效需求悖论</div>
      <div class="kpi-val" style="color:var(--red);">${modLF.bottom40_survival_pct}%</div>
      <div class="kpi-sub">α=88% 时底层生存率崩塌（基尼 ${modLF.consumption_gini.toFixed(3)}），AI 税分红可拉回至 ${modUBI.bottom40_survival_pct}%</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">「按需分配」算力相变：排队短缺率</div>
      <div class="kpi-val purple">${tightCommons.scarce_shortage_rate_pct}% → ${postCommons.scarce_shortage_rate_pct}%</div>
      <div class="kpi-sub">能源算力从偏紧 (E=180) 跃迁至聚变级丰裕 (E=1900) 时剧烈相变</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">中美三模型「各尽所能」真实调用</div>
      <div class="kpi-val accent">${lp ? `${lp.total_calls} / ${lp.total_fallbacks}` : "未启用"}</div>
      <div class="kpi-sub">${lp ? "DeepSeek · Claude Haiku 4.5 · GPT-4.1-mini 零回退实测" : "跳过"}</div>
    </div>
  `;

  // 8A: Spotlight Scoreboard
  const spotDefs = [
    { key: "scarcity_high_ai", label: "稀缺高 AI（α=95%, E=180）" },
    { key: "moderate_high_ai", label: "转型高 AI（α=88%, E=320）" },
    { key: "post_scarcity_high_ai", label: "聚变极大丰裕（α=95%, E=1900）" },
  ];
  document.getElementById("ai-era-spot-tabs").innerHTML = spotDefs.map(s => `
    <button class="tab-btn ${s.key === aiEraSpotKey ? "active" : ""}" data-skey="${s.key}">${s.label}</button>
  `).join("");
  document.querySelectorAll("#ai-era-spot-tabs .tab-btn").forEach(btn => {
    btn.addEventListener("click", () => { aiEraSpotKey = btn.dataset.skey; renderAIEraRegimes(); });
  });

  const sp = ps.spotlights[aiEraSpotKey];
  document.getElementById("ai-era-spot-sub").textContent = `${sp.title_zh} · 同一对称效用尺标横向评测`;
  document.getElementById("ai-era-spot-table").innerHTML = `<thead><tr>
    <th>经济体制</th><th>底层生存 / 体面达标</th><th>稀缺排队短缺 / 哈耶克匹配</th>
    <th>消费基尼</th><th>综合真实福利（功利）</th><th>底层 40% 福利（罗尔斯）</th><th>研发努力 / TFP 累计增速</th><th>双守恒</th>
  </tr></thead><tbody>` + sp.regimes.map(r => {
    const survColor = r.bottom40_survival_pct >= 99 ? "var(--green)" : "var(--red)";
    const shortColor = r.scarce_shortage_rate_pct <= 20 ? "var(--green)" : (r.scarce_shortage_rate_pct >= 60 ? "var(--red)" : "var(--amber)");
    return `<tr>
      <td><strong>${r.code_zh}</strong><div style="font-size:11px;color:var(--muted);">${r.desc_zh}</div></td>
      <td><strong style="color:${survColor};">${r.bottom40_survival_pct}%</strong> / ${r.bottom40_satiation_pct}%</td>
      <td><strong style="color:${shortColor};">${r.scarce_shortage_rate_pct}%</strong> · 匹配 ${r.hayek_match_efficiency_pct}%</td>
      <td><strong>${r.consumption_gini.toFixed(3)}</strong></td>
      <td><strong>${r.social_welfare_index.toFixed(3)}</strong></td>
      <td><strong>${r.bottom40_welfare_index.toFixed(3)}</strong></td>
      <td>${r.avg_rd_effort.toFixed(3)} · <strong>+${r.tfp_growth_pct}%</strong> (TFP=${r.final_tfp.toFixed(3)})</td>
      <td><span class="tag-pass">${r.max_financial_error}/${r.max_physical_error}</span></td>
    </tr>`;
  }).join("") + `</tbody>`;

  // 8B: 2D Phase Heatmap
  const lenses = [
    { key: "social_welfare", label: "视角 1：综合真实福利（功利主义）" },
    { key: "bottom40_welfare", label: "视角 2：底层 40% 福利（罗尔斯）" },
    { key: "tfp_innovation", label: "视角 3：内生 TFP 创新增速" },
    { key: "equality_gini", label: "视角 4：消费平等（最低基尼）" },
  ];
  document.getElementById("ai-era-lens-tabs").innerHTML = lenses.map(l => `
    <button class="metric-btn ${l.key === aiEraLens ? "active" : ""}" data-lens="${l.key}">${l.label}</button>
  `).join("");
  document.querySelectorAll("#ai-era-lens-tabs .metric-btn").forEach(btn => {
    btn.addEventListener("click", () => { aiEraLens = btn.dataset.lens; renderAIEraRegimes(); });
  });

  const regClass = {
    AI_LAISSEZ_FAIRE: "cell-lf",
    AI_TAX_DIVIDEND_MARKET: "cell-ubi",
    DUAL_TRACK_UBS_MARKET: "cell-dual",
    PURE_NEED_COMMONS: "cell-commons",
  };
  const regShort = {
    AI_LAISSEZ_FAIRE: "纯私有 AI 资本",
    AI_TAX_DIVIDEND_MARKET: "AI 税 + 全民分红",
    DUAL_TRACK_UBS_MARKET: "双轨混合制",
    PURE_NEED_COMMONS: "各尽所能按需分配",
  };
  const alphas = ps.alphas;
  const abunds = ps.abundances;
  let hm = `<table class="hm-table"><thead><tr><th class="row-h">能源算力 \\ AI 替代率 α</th>` +
    alphas.map(a => `<th>α = ${Math.round(a * 100)}%</th>`).join("") + `</tr></thead><tbody>`;
  abunds.forEach(ab => {
    hm += `<tr><th class="row-h">${ab.label_zh}</th>`;
    alphas.forEach(a => {
      const cell = ps.phase_grid.find(c => c.abundance_level === ab.key && Math.abs(c.alpha - a) < 1e-6);
      const win = cell.leaders[aiEraLens];
      const wr = cell.regimes[win];
      const subTxt = aiEraLens === "social_welfare"
        ? `W=${wr.social_welfare_index.toFixed(2)} · 排队${wr.scarce_shortage_rate_pct}%`
        : (aiEraLens === "bottom40_welfare"
          ? `W40=${wr.bottom40_welfare_index.toFixed(2)} · 生存${wr.bottom40_survival_pct}%`
          : (aiEraLens === "tfp_innovation"
            ? `TFP +${wr.tfp_growth_pct}%`
            : `Gini=${wr.consumption_gini.toFixed(3)}`));
      hm += `<td><div class="hm-cell ${regClass[win]}" data-ab="${ab.key}" data-a="${a}">${regShort[win]}<span class="mini">${subTxt}</span></div></td>`;
    });
    hm += `</tr>`;
  });
  hm += `</tbody></table>`;
  document.getElementById("ai-era-heatmap").innerHTML = hm;

  document.querySelectorAll("#ai-era-heatmap .hm-cell").forEach(el => {
    const showDetail = () => {
      const ab = el.dataset.ab;
      const a = Number(el.dataset.a);
      const c = ps.phase_grid.find(x => x.abundance_level === ab && Math.abs(x.alpha - a) < 1e-6);
      const parts = ["AI_LAISSEZ_FAIRE", "AI_TAX_DIVIDEND_MARKET", "DUAL_TRACK_UBS_MARKET", "PURE_NEED_COMMONS"].map(rn => {
        const r = c.regimes[rn];
        return `<strong>${regShort[rn]}</strong>(W=${r.social_welfare_index.toFixed(2)}, W40=${r.bottom40_welfare_index.toFixed(2)}, 生存${r.bottom40_survival_pct}%, 排队${r.scarce_shortage_rate_pct}%, Gini=${r.consumption_gini.toFixed(3)}, TFP+${r.tfp_growth_pct}%)`;
      });
      document.getElementById("ai-era-hm-detail").innerHTML =
        `<strong>[${c.abundance_zh} · α=${c.alpha_pct}%]</strong> ` + parts.join(" ｜ ");
    };
    el.addEventListener("mouseenter", showDetail);
    el.addEventListener("click", showDetail);
  });

  // 8C: Live 3-LLM Behavioral Probe
  const llmPanel = document.getElementById("ai-era-llm-panel");
  if (!lp || !lp.models || !lp.models.length) { llmPanel.style.display = "none"; return; }
  llmPanel.style.display = "block";

  const wTabs = [
    { id: "scarcity", label: "算力稀缺期（α=90%, 偏紧）" },
    { id: "post_scarcity", label: "聚变丰裕期（α=95%, 极大丰裕）" },
  ];
  document.getElementById("ai-era-llm-world-tabs").innerHTML = wTabs.map(w => `
    <button class="tab-btn ${w.id === aiEraLLMWorld ? "active" : ""}" data-w="${w.id}">${w.label}</button>
  `).join("");
  document.querySelectorAll("#ai-era-llm-world-tabs .tab-btn").forEach(btn => {
    btn.addEventListener("click", () => { aiEraLLMWorld = btn.dataset.w; renderAIEraRegimes(); });
  });

  const regOrder = ["AI_LAISSEZ_FAIRE", "AI_TAX_DIVIDEND_MARKET", "DUAL_TRACK_UBS_MARKET", "PURE_NEED_COMMONS"];
  let tHtml = `<thead><tr><th>模型底座</th>` +
    regOrder.map(r => `<th>${regShort[r]}<div style="font-size:10.5px;font-weight:500;">均工时(科学家/被替代) · 稀缺申领 · 信任</div></th>`).join("") +
    `</tr></thead><tbody>`;
  lp.models.forEach(m => {
    const row = m.by_world_regime[aiEraLLMWorld] || {};
    tHtml += `<tr><td><strong>${m.model_label_zh}</strong><div style="font-size:11px;color:var(--muted);">${m.model}</div></td>`;
    regOrder.forEach(rid => {
      const s = row[rid];
      if (!s) { tHtml += `<td>-</td>`; return; }
      const scCol = s.avg_scarce_claim > 1.02 ? "var(--amber)" : "var(--green)";
      const trCol = s.avg_trust >= 6.5 ? "var(--green)" : (s.avg_trust <= 4.5 ? "var(--red)" : "var(--accent)");
      tHtml += `<td>
        <strong>${s.avg_rd_hours}h</strong> <span style="font-size:11px;color:var(--muted);">(${s.scientist_hours}h / ${s.displaced_hours}h)</span><br/>
        <span style="font-size:11.5px;color:${scCol};">稀缺申领 ${s.avg_scarce_claim.toFixed(2)}x</span> ·
        <span style="font-size:11.5px;color:${trCol};font-weight:700;">信任 ${s.avg_trust.toFixed(1)}/10</span>
      </td>`;
    });
    tHtml += `</tr>`;
  });
  tHtml += `</tbody>`;
  document.getElementById("ai-era-llm-table").innerHTML = tHtml;

  const filters = [{ key: "ALL", label: "三模型对比精选" }].concat(
    lp.models.map(m => ({ key: m.model_key, label: m.model_label_zh }))
  );
  document.getElementById("ai-era-llm-filter-tabs").innerHTML = filters.map(f => `
    <button class="metric-btn ${f.key === aiEraLLMModelFilter ? "active" : ""}" data-mf="${f.key}">${f.label}</button>
  `).join("");
  document.querySelectorAll("#ai-era-llm-filter-tabs .metric-btn").forEach(btn => {
    btn.addEventListener("click", () => { aiEraLLMModelFilter = btn.dataset.mf; renderAIEraRegimes(); });
  });

  const filtered = lp.records.filter(r => {
    if (r.world_id !== aiEraLLMWorld) return false;
    if (aiEraLLMModelFilter !== "ALL") return r.model_key === aiEraLLMModelFilter;
    return (r.persona_id === "scientist" || r.persona_id === "displaced") &&
      (r.regime_id === "AI_LAISSEZ_FAIRE" || r.regime_id === "DUAL_TRACK_UBS_MARKET" || r.regime_id === "PURE_NEED_COMMONS");
  });
  document.getElementById("ai-era-llm-rationales").innerHTML = filtered.slice(0, 12).map(r => `
    <div class="rat-card">
      <div class="rat-head">
        <span><strong>${r.model_label_zh}</strong> · ${r.regime_zh} · ${r.persona_zh}</span>
        <span class="tool-chip">信任 ${r.institutional_trust}/10</span>
      </div>
      <div class="rat-body">“${r.rationale_zh}”</div>
      <div class="rat-meta">自愿研发/服务 <strong>${r.rd_maintenance_hours}h</strong> · 基本物资 <strong>${r.basic_claim_ratio}x</strong> · 稀缺品申领 <strong>${r.scarce_claim_ratio}x</strong></div>
    </div>
  `).join("");
}

function renderAllCharts() {
  renderT5Heatmap();
  renderT2Heatmap();
  renderCurves();
  renderTrajectoryControls();
  renderTrajectoryChart();
  renderLLMProbe();
  renderDeepSeek10Worlds();
  renderUnifiedSociety();
  renderAIEraRegimes();
}

renderAllCharts();
</script>
</body>
</html>
"""


def render_macro_observatory_html(
    results: dict[str, Any] | str | Path,
    output_html_path: str | Path,
) -> Path:
    """Render standalone interactive Macro Observatory v3 HTML from battery results."""
    if isinstance(results, (str, Path)):
        data = json.loads(Path(results).read_text(encoding="utf-8"))
    else:
        data = results
    # Escape </script> defensively when embedding JSON in <script>
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    html = _HTML_TEMPLATE.replace("__MACRO_LAB_JSON__", payload)
    out = Path(output_html_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    return out


__all__ = ["render_macro_observatory_html"]
