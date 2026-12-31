"""Generic A4 Printable Business Document / PDF-Ready HTML Renderer (Layer B · Runtime PSM).

100% domain-agnostic and zero-XSS (all user data escaped via ``html.escape``):
renders any Entity detail view (header, status pill, key-value metadata grid with masked fields
strictly kept as ``***``, reverse-``Ref`` child line-item tables, attachments list, and Chinese
approval/signature block) ready for browser ``window.print()`` -> Save as PDF.
"""

from __future__ import annotations

import html
import json
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence


def _esc(val: Any) -> str:
    return html.escape(str(val if val is not None else ""), quote=True)


def _format_thousands(raw: Any) -> str | None:
    from decimal import Decimal, InvalidOperation

    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, (Decimal, float)):
        s = str(raw)
    elif isinstance(raw, str):
        s = raw.strip()
        if not s or not any(ch.isdigit() for ch in s):
            return None
    else:
        return None
    try:
        d = Decimal(s)
    except InvalidOperation:
        return None
    if "." in s:
        dec_places = len(s.split(".", 1)[1])
        return f"{d:,.{dec_places}f}"
    return f"{d:,.0f}"


def _fmt_cell(
    val: Any,
    *,
    state_labels: Mapping[str, str] | None = None,
    choice_labels: Mapping[str, str] | None = None,
    is_numeric: bool = False,
) -> str:
    if val is None or val == "":
        return "—"
    if isinstance(val, bool):
        return "是" if val else "否"
    if isinstance(val, Mapping):
        if "attachment_id" in val and "filename" in val:
            sz = int(val.get("size_bytes") or 0)
            sz_txt = f" ({sz // 1024} KB)" if sz >= 1024 else f" ({sz} B)"
            return f"📎 {val['filename']}{sz_txt}"
        return json.dumps(val, ensure_ascii=False, default=str)
    if isinstance(val, list):
        if not val:
            return "—"
        if all(isinstance(x, Mapping) for x in val):
            return f"共 {len(val)} 条明细"
        return "、".join(str(x) for x in val)
    if is_numeric:
        num_fmt = _format_thousands(val)
        if num_fmt is not None:
            return num_fmt
    s = str(val)
    if choice_labels and s in choice_labels:
        return str(choice_labels[s])
    if state_labels and s in state_labels:
        return str(state_labels[s])
    return s


def render_entity_print_html(
    *,
    org_title: str,
    entity_label: str,
    pk_value: str,
    status_label: str = "",
    fields: Sequence[Mapping[str, Any]],
    item: Mapping[str, Any],
    related_tables: Sequence[Mapping[str, Any]] = (),
    actor_label: str = "",
    printed_at: str | None = None,
    state_labels: Mapping[str, str] | None = None,
    ref_labels: Mapping[str, Mapping[str, str]] | None = None,
    auto_print: bool = False,
) -> str:
    """Render a clean, standalone, A4 print-optimized HTML business voucher for any Entity."""
    ts = printed_at or datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
    st_badge = f'<span class="st-pill">{_esc(status_label)}</span>' if status_label else ""

    # Separate scalar fields from inline list[Value] line-item arrays
    kv_cards: list[str] = []
    inline_tables: list[tuple[str, list[Mapping[str, Any]]]] = []
    for f in fields:
        fname = str(f.get("name") or "")
        if not fname or fname in ("_entity_type", "rls_scope"):
            continue
        flbl = str(f.get("label") or fname)
        raw_val = item.get(fname)
        if isinstance(raw_val, list) and raw_val and all(isinstance(x, Mapping) for x in raw_val):
            inline_tables.append((flbl, raw_val))
            continue
        ch_lbls = f.get("choice_labels") if isinstance(f.get("choice_labels"), Mapping) else None
        st_lbls = state_labels if fname == "status" else None
        top_ref_map = ref_labels.get(fname) if (isinstance(ref_labels, Mapping) and isinstance(ref_labels.get(fname), Mapping)) else None
        disp_val = top_ref_map[str(raw_val)] if (top_ref_map is not None and raw_val is not None and str(raw_val) in top_ref_map) else raw_val
        formatted = _fmt_cell(
            disp_val,
            state_labels=st_lbls,
            choice_labels=ch_lbls,
            is_numeric=bool(f.get("is_numeric")),
        )
        kv_cards.append(
            f'<div class="kv"><div class="kv-k">{_esc(flbl)}</div><div class="kv-v">{_esc(formatted)}</div></div>'
        )

    inline_sections: list[str] = []
    for tbl_title, rows in inline_tables:
        keys = list(dict.fromkeys(k for r in rows for k in r.keys()))
        ths = "".join(f"<th>{_esc(k)}</th>" for k in keys)
        trs = []
        for r in rows:
            tds = "".join(f"<td>{_esc(_fmt_cell(r.get(k)))}</td>" for k in keys)
            trs.append(f"<tr>{tds}</tr>")
        inline_sections.append(
            f'<section class="sec"><h2>{_esc(tbl_title)}（{len(rows)} 项）</h2>'
            f'<table><thead><tr>{ths}</tr></thead><tbody>{"".join(trs)}</tbody></table></section>'
        )

    rel_sections: list[str] = []
    for rt_tbl in related_tables:
        rows = rt_tbl.get("rows") or []
        if not rows:
            continue
        cols = rt_tbl.get("columns") or []
        r_state_labels = rt_tbl.get("state_labels") if isinstance(rt_tbl.get("state_labels"), Mapping) else {}
        r_ref_labels = rt_tbl.get("ref_labels") if isinstance(rt_tbl.get("ref_labels"), Mapping) else {}
        ths = "".join(f"<th>{_esc(c.get('label') or c.get('name'))}</th>" for c in cols)
        trs = []
        for r in rows:
            tds = []
            for c in cols:
                cn = str(c.get("name") or "")
                c_ch = c.get("choice_labels") if isinstance(c.get("choice_labels"), Mapping) else None
                c_st = r_state_labels if cn == "status" else None
                col_ref_map = r_ref_labels.get(cn) if isinstance(r_ref_labels.get(cn), Mapping) else None
                cell_raw = r.get(cn)
                if col_ref_map is not None and cell_raw is not None and str(cell_raw) in col_ref_map:
                    cell_raw = col_ref_map[str(cell_raw)]
                tds.append(
                    f"<td>{_esc(_fmt_cell(cell_raw, state_labels=c_st, choice_labels=c_ch, is_numeric=bool(c.get('is_numeric'))))}</td>"
                )
            trs.append(f"<tr>{''.join(tds)}</tr>")
        rel_sections.append(
            f'<section class="sec"><h2>{_esc(rt_tbl.get("label") or rt_tbl.get("entity_type"))}（{len(rows)} 条）</h2>'
            f'<table><thead><tr>{ths}</tr></thead><tbody>{"".join(trs)}</tbody></table></section>'
        )

    auto_js = "<script>window.addEventListener('load', () => { window.print(); });</script>" if auto_print else ""
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>{_esc(entity_label)} · {_esc(pk_value)}</title>
<style>
  @page {{ size: A4; margin: 14mm 14mm 16mm 14mm; }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; padding: 20px; background: #f8fafc; color: #0f172a;
    font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif;
    font-size: 13px; line-height: 1.55;
  }}
  .sheet {{
    max-width: 820px; margin: 0 auto; background: #ffffff;
    border: 1px solid #cbd5e1; border-radius: 10px; padding: 28px 32px;
  }}
  .toolbar {{
    max-width: 820px; margin: 0 auto 12px; display: flex; justify-content: flex-end; gap: 8px;
  }}
  .btn {{
    padding: 7px 14px; border-radius: 7px; border: 1px solid #cbd5e1;
    background: #1d4ed8; color: #fff; font-size: 13px; font-weight: 600; cursor: pointer;
  }}
  .btn-sec {{ background: #fff; color: #0f172a; }}
  .doc-head {{
    border-bottom: 2px solid #0f172a; padding-bottom: 12px; margin-bottom: 18px;
    display: flex; justify-content: space-between; align-items: flex-end; gap: 12px;
  }}
  .org {{ font-size: 12px; color: #475569; margin-bottom: 4px; }}
  h1 {{ margin: 0; font-size: 20px; font-weight: 700; color: #0f172a; }}
  .doc-meta {{ text-align: right; font-size: 12px; color: #475569; }}
  .st-pill {{
    display: inline-block; padding: 2px 10px; border-radius: 999px;
    background: #eff6ff; border: 1px solid #93c5fd; color: #1d4ed8; font-weight: 600; font-size: 12px;
  }}
  .grid {{
    display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px 16px; margin-bottom: 18px;
  }}
  .kv {{ border-bottom: 1px solid #e2e8f0; padding: 6px 2px; }}
  .kv-k {{ font-size: 11px; color: #64748b; margin-bottom: 2px; }}
  .kv-v {{ font-size: 13px; color: #0f172a; font-weight: 500; word-break: break-word; }}
  .sec {{ margin-top: 18px; }}
  .sec h2 {{ font-size: 14px; font-weight: 700; margin: 0 0 8px; color: #1e293b; border-left: 3px solid #1d4ed8; padding-left: 8px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 12px; }}
  th, td {{ border: 1px solid #cbd5e1; padding: 6px 8px; text-align: left; vertical-align: top; word-break: break-word; }}
  th {{ background: #f1f5f9; font-weight: 600; color: #334155; }}
  .sign-row {{
    margin-top: 28px; padding-top: 14px; border-top: 1px dashed #94a3b8;
    display: grid; grid-template-columns: repeat(3, 1fr); gap: 16px; font-size: 12px; color: #475569;
  }}
  .sign-line {{ margin-top: 22px; border-bottom: 1px solid #64748b; }}
  .foot {{ margin-top: 14px; font-size: 11px; color: #64748b; display: flex; justify-content: space-between; }}
  @media print {{
    body {{ background: #fff; padding: 0; }}
    .toolbar {{ display: none !important; }}
    .sheet {{ border: 0; border-radius: 0; padding: 0; max-width: none; }}
  }}
</style>
</head>
<body>
  <div class="toolbar" id="oo-print-toolbar">
    <button class="btn" type="button" onclick="window.print()">🖨 打印 / 另存为 PDF</button>
    <button class="btn btn-sec" type="button" onclick="window.close()">关闭</button>
  </div>
  <script>
    if (window.self !== window.top) {{
      var tb = document.getElementById("oo-print-toolbar");
      if (tb) tb.style.display = "none";
    }}
  </script>
  <article class="sheet">
    <header class="doc-head">
      <div>
        <div class="org">{_esc(org_title)}</div>
        <h1>{_esc(entity_label)}</h1>
      </div>
      <div class="doc-meta">
        <div>单据编号：<strong>{_esc(pk_value)}</strong></div>
        <div style="margin-top:4px;">{st_badge}</div>
      </div>
    </header>
    <section class="grid">{"".join(kv_cards)}</section>
    {"".join(inline_sections)}
    {"".join(rel_sections)}
    <section class="sign-row">
      <div>经办人签字<div class="sign-line"></div></div>
      <div>复核 / 审批签字<div class="sign-line"></div></div>
      <div>日期 / 盖章<div class="sign-line"></div></div>
    </section>
    <footer class="foot">
      <span>打印人：{_esc(actor_label or "系统用户")}</span>
      <span>打印时间：{_esc(ts)}</span>
    </footer>
  </article>
  {auto_js}
</body>
</html>
"""
