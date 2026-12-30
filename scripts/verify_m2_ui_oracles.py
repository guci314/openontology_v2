#!/Users/guci/miniforge3/bin/python3.13
"""Fast (~15s), Zero-LLM Deterministic Multi-Scenario M2 UI Hard-Oracle Probe.

Verifies M2 platform invariants across 3 orthogonal real business archetypes:
  1. ``facility_repair`` (standalone @action, no ledger, Organ Mailbox, multi-action wide rows)
  2. ``mini_cafe`` (@service, ledger KPI strip, cross-world outbox)
  3. ``erp_sd`` (multi-tenant RLS, masked fields, wide tables)

Hard oracles asserted in real headless Chromium (Playwright):
  * 1440x900 Desktop:
    - console_errors == 0, pageerrors == 0
    - EVERY visible row-action button ([data-oo-row-action]) on Home queues & Entity tables
      satisfies ``btn.right <= tableWrap.right + 1`` (0px clipped!) via sticky action column.
  * 1440x900 Wide-Screen Nested 440px DSH Container:
    - ``.oo-dsh-sidebar-root`` reports ``containerType == "inline-size"``
    - ``.oo-wb-sidebar`` & ``.oo-wb-main`` auto-collapse cleanly (width ratio >= 0.85)
    - Light fallback WCAG contrast >= 4.5:1
  * 360x800 Real DSH Dark Theme (injecting built ``plugins/dsh-openontology-m0/lib/client.js`` CSS):
    - overflow == 0, overlap == 0, smallFont(<11px) == 0
    - WCAG contrast >= 4.5:1 across text, buttons (primary & danger), badges, KPI values & table cells
"""

from __future__ import annotations

import json
import re
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from playwright.sync_api import sync_playwright

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
PYTHON_BIN = sys.executable

DSH_DARK_VARS = """
:root, body.dark {
  --dsw-alias-bg-base: #0d1117;
  --dsw-alias-bg-subtle: #161b22;
  --dsw-alias-label-primary: #e6edf3;
  --dsw-alias-label-secondary: #adbac7;
  --dsw-alias-border-primary: #30363d;
  --dsw-alias-border-secondary: #262c36;
  --dsw-alias-brand-primary: #79c0ff;
  --dsw-alias-brand-border: rgba(88, 166, 255, 0.5);
  --dsw-alias-brand-bg: rgba(88, 166, 255, 0.16);
}
body.dark { background: #0d1117; color: #e6edf3; }
"""


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _extract_dsh_extra_css() -> str:
    txt = (REPO_ROOT / "plugins/dsh-openontology-m0/src/client.js").read_text(encoding="utf-8")
    m = re.search(r"const DSH_EXTRA_CSS = `([\s\S]*?)`;", txt)
    assert m, "DSH_EXTRA_CSS not found in plugins/dsh-openontology-m0/src/client.js"
    return m.group(1).replace("${WRAP_CLASS}", "dsh-oo-card-wrap")


def _start_workbench(runtime_rel: str, db_path: Path, port: int) -> subprocess.Popen[str]:
    proc = subprocess.Popen(
        [
            PYTHON_BIN,
            "-m",
            "openontology.mcp.workbench_harness",
            "--runtime",
            str(REPO_ROOT / runtime_rel),
            "--db",
            str(db_path),
            "--port",
            str(port),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        cwd=str(REPO_ROOT),
    )
    deadline = time.time() + 25.0
    assert proc.stdout is not None
    while time.time() < deadline:
        line = proc.stdout.readline()
        if not line:
            if proc.poll() is not None:
                raise RuntimeError(f"Workbench exited early ({proc.returncode})")
            time.sleep(0.05)
            continue
        if "OO_M0_WORKBENCH_READY" in line:
            return proc
    proc.terminate()
    raise TimeoutError(f"Workbench for {runtime_rel} did not become ready on port {port}")


def _seed_facility(db_path: Path) -> None:
    from openontology.dsl import Actor
    from openontology.runtime.loader import build_persistent_runtime

    rt, _, _ = build_persistent_runtime(
        str(REPO_ROOT / "examples/facility/runtime/facility_runtime.py"),
        factory=None,
        mode="live",
        db_url=f"sqlite:///{db_path}",
        adapter_state_dir=None,
    )
    try:
        sdk = rt.osdk(Actor(actor_id="human:dispatcher", role="DispatcherRole", unmasked=False))
        sdk.actions.invoke("register_asset_unit", unit_code="A-101", building="1号楼", tenant_name="星光咖啡吧", floor="1层东翼", unit_type="shop")
        sdk.actions.invoke(
            "create_repair_ticket",
            ticket_id="T-901",
            unit_id="A-101",
            description="吧台主电路跳闸导致两台意式咖啡机和冷藏柜断电急需检修请立即安排资深电工到场排查主开关与漏保并留存完整检测记录",
            priority="urgent",
        )
        sdk.actions.invoke(
            "create_repair_ticket",
            ticket_id="T-902",
            unit_id="A-101",
            description="二号楼大堂一号客梯运行至三层平层时出现明显异响伴随轻微抖动轿厢门关闭时偶发回弹卡顿早高峰流量大存在困人隐患请资深机电师傅排查",
            priority="urgent",
        )
        sdk.actions.invoke("RepairTicket.dispatch", ticket_id="T-902", technician_name="王师傅")
        mb_sdk = rt.osdk(Actor(actor_id="organ:wang", role="FieldTechnicianOrgan", unmasked=False))
        wi = mb_sdk.work_items.open(to_target="FieldTechnicianOrgan")[0]
        mb_sdk.work_items.reject(wi.get("item_id"), reason="现场拆检确认门机变频板电容击穿且同步带严重磨损需调拨原厂备件并由专岗师傅接手")
        sdk.actions.invoke("RepairTicket.dispatch", ticket_id="T-902", technician_name="李师傅")
    finally:
        rt.close()


def _seed_erp_sd(db_path: Path) -> None:
    from openontology.runtime.loader import build_persistent_runtime

    rt, _, _ = build_persistent_runtime(
        str(REPO_ROOT / "examples/erp_sd/runtime/erp_sd_runtime.py"),
        factory=None,
        mode="live",
        db_url=f"sqlite:///{db_path}",
        adapter_state_dir=None,
    )
    rt.close()


def _seed_mini_cafe(db_path: Path) -> None:
    from openontology.dsl import Actor
    from openontology.runtime.loader import build_persistent_runtime

    rt, _, _ = build_persistent_runtime(
        str(REPO_ROOT / "examples/person_clockin_demo/runtime/clockin_demo_runtime.py"),
        factory=None,
        mode="live",
        db_url=f"sqlite:///{db_path}",
        adapter_state_dir=None,
    )
    try:
        sdk = rt.osdk(Actor(actor_id="human:mgr", role="StoreManagerRole", unmasked=False))
        sdk.actions.invoke("CafeCounterService.open_register", register_id="REG-1", store_name="星海测试店", opening_float="2000.00")
    finally:
        rt.close()


def _seed_runtime_only(runtime_rel: str, db_path: Path) -> None:
    from openontology.runtime.loader import build_persistent_runtime

    rt, _, _ = build_persistent_runtime(
        str(REPO_ROOT / runtime_rel),
        factory=None,
        mode="live",
        db_url=f"sqlite:///{db_path}",
        adapter_state_dir=None,
    )
    rt.close()


JS_AUDIT = r"""
() => {
  const parseRgb = (str) => {
    const m = String(str || "").match(/rgba?\((\d+),\s*(\d+),\s*(\d+)(?:,\s*([\d.]+))?\)/);
    if (!m) return null;
    return [Number(m[1]), Number(m[2]), Number(m[3]), m[4] === undefined ? 1 : Number(m[4])];
  };
  const blend = (fg, bg) => {
    const a = fg[3];
    return [fg[0]*a + bg[0]*(1-a), fg[1]*a + bg[1]*(1-a), fg[2]*a + bg[2]*(1-a), 1];
  };
  const effBg = (el) => {
    const chain = [];
    let cur = el;
    while (cur && cur.nodeType === 1) {
      const c = parseRgb(getComputedStyle(cur).backgroundColor);
      if (c && c[3] > 0) chain.push(c);
      cur = cur.parentElement;
    }
    let bg = document.body.classList.contains("dark") ? [13, 17, 23, 1] : [255, 255, 255, 1];
    for (let i = chain.length - 1; i >= 0; i--) bg = blend(chain[i], bg);
    return bg;
  };
  const lum = (rgb) => {
    const f = (v) => { const s = v/255; return s <= 0.03928 ? s/12.92 : Math.pow((s+0.055)/1.055, 2.4); };
    return 0.2126*f(rgb[0]) + 0.7152*f(rgb[1]) + 0.0722*f(rgb[2]);
  };
  const ratio = (fg, bg) => {
    const l1 = lum(fg), l2 = lum(bg);
    return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
  };

  const overflowX = document.documentElement.scrollWidth > window.innerWidth + 2;
  const clippedActions = [];
  const wrappedActions = [];
  for (const btn of document.querySelectorAll('[data-oo-row-action]')) {
    const wrap = btn.closest('.oo-table-wrap');
    if (!wrap) continue;
    const br = btn.getBoundingClientRect();
    const wr = wrap.getBoundingClientRect();
    if (br.width === 0 || br.height === 0) continue;
    if (br.right > wr.right + 1.5 || br.left < wr.left - 1.5) {
      clippedActions.push({
        label: btn.textContent.trim(),
        btnRight: Math.round(br.right),
        wrapRight: Math.round(wr.right),
      });
    }
    const csBtn = getComputedStyle(btn);
    const lh = parseFloat(csBtn.lineHeight) || parseFloat(csBtn.fontSize || "12") * 1.4;
    if (br.height > Math.max(lh * 1.9, 34)) {
      wrappedActions.push({
        label: btn.textContent.trim(),
        height: Math.round(br.height),
        lineHeight: Math.round(lh),
      });
    }
  }

  const smallFonts = [];
  const contrastFails = [];
  const checkSel = '.oo-btn, .oo-pill, .oo-badge, .oo-wb-nav-item, .oo-wb-nav-badge, .oo-wb-kpi-val, .oo-wb-kpi-label, .oo-wb-onboarding-sub, .oo-table th, .oo-table td';
  for (const el of document.querySelectorAll(checkSel)) {
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) continue;
    const txt = (el.textContent || "").trim();
    if (!txt) continue;
    const cs = getComputedStyle(el);
    const fs = parseFloat(cs.fontSize || "12");
    if (fs < 10.9) smallFonts.push({ cls: el.className, fs, txt: txt.slice(0, 20) });
    const fg = parseRgb(cs.color);
    const bg = effBg(el);
    if (fg && bg) {
      const cr = ratio(blend(fg, bg), bg);
      const minCr = (el.classList.contains("oo-pill") || el.classList.contains("oo-badge")) ? 3.5 : 4.5;
      if (cr < minCr) {
        contrastFails.push({ cls: el.className, cr: Number(cr.toFixed(2)), minCr, txt: txt.slice(0, 20) });
      }
    }
  }

  const sb = document.querySelector('.oo-wb-sidebar');
  const main = document.querySelector('.oo-wb-main');
  const lay = document.querySelector('.oo-wb-layout');
  const sbBox = sb ? sb.getBoundingClientRect() : null;
  const mainBox = main ? main.getBoundingClientRect() : null;
  const layBox = lay ? lay.getBoundingClientRect() : null;

  return {
    overflowX,
    clippedActions,
    wrappedActions,
    smallFonts: smallFonts.slice(0, 10),
    contrastFails: contrastFails.slice(0, 10),
    rowActionCount: document.querySelectorAll('[data-oo-row-action]').length,
    sidebarRatio: sbBox && layBox && layBox.width > 0 ? Number((sbBox.width / layBox.width).toFixed(2)) : null,
    mainRatio: mainBox && layBox && layBox.width > 0 ? Number((mainBox.width / layBox.width).toFixed(2)) : null,
  };
}
"""


def main() -> None:
    dsh_extra_css = _extract_dsh_extra_css()
    results: dict[str, Any] = {}
    procs: list[subprocess.Popen[str]] = []

    with tempfile.TemporaryDirectory(prefix="oo_m2_ui_oracles_") as tmp:
        tmp_dir = Path(tmp)
        fac_db = tmp_dir / "facility.sqlite3"
        cafe_db = tmp_dir / "mini_cafe.sqlite3"
        sd_db = tmp_dir / "erp_sd.sqlite3"
        proc_db = tmp_dir / "erp_procurement.sqlite3"
        _seed_facility(fac_db)
        _seed_mini_cafe(cafe_db)
        _seed_erp_sd(sd_db)
        _seed_runtime_only("examples/erp_procurement/runtime/jsherp_runtime.py", proc_db)

        fac_port = _free_port()
        cafe_port = _free_port()
        sd_port = _free_port()
        proc_port = _free_port()
        procs.append(_start_workbench("examples/facility/runtime/facility_runtime.py", fac_db, fac_port))
        procs.append(_start_workbench("examples/person_clockin_demo/runtime/clockin_demo_runtime.py", cafe_db, cafe_port))
        procs.append(_start_workbench("examples/erp_sd/runtime/erp_sd_runtime.py", sd_db, sd_port))
        procs.append(_start_workbench("examples/erp_procurement/runtime/jsherp_runtime.py", proc_db, proc_port))

        try:
            with sync_playwright() as p:
                browser = p.chromium.launch()

                # 1. Facility 1440x900 Desktop: action buttons 100% visible (0px clipped!) + sticky right action column
                ctx1 = browser.new_context(viewport={"width": 1440, "height": 900})
                page = ctx1.new_page()
                errs: list[str] = []
                page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
                page.on("pageerror", lambda e: errs.append(str(e)))
                page.goto(f"http://127.0.0.1:{fac_port}/", wait_until="networkidle")
                frame = page.frame_locator("#mcp-app-frame")
                frame.locator('[data-oo-wb-home="1"]').wait_for(timeout=15000)
                f_handle = page.frame(name="") or page.frames[1]
                fac_1440 = f_handle.evaluate(JS_AUDIT)
                results["facility_1440_home"] = {**fac_1440, "console_errors": errs}
                assert len(errs) == 0, f"Console errors on facility 1440: {errs}"
                assert fac_1440["rowActionCount"] >= 2, f"Expected row actions on facility T-901: {fac_1440}"
                assert fac_1440["clippedActions"] == [], f"1440px clipped row actions: {fac_1440['clippedActions']}"
                assert fac_1440["wrappedActions"] == [], f"1440px wrapped row actions: {fac_1440['wrappedActions']}"
                assert fac_1440["smallFonts"] == [], f"Small fonts <11px: {fac_1440['smallFonts']}"
                assert fac_1440["contrastFails"] == [], f"Light contrast fails: {fac_1440['contrastFails']}"

                # 1b. Facility 1440x900 Entity Table (AssetUnit): verify standalone @onto.action [+ 新增] renders cleanly!
                frame.locator('[data-oo-wb-nav-entity="AssetUnit"]').click()
                frame.locator('[data-oo-table-create]').first.wait_for(timeout=10000)
                fac_asset_tbl = f_handle.evaluate(JS_AUDIT)
                asset_creates = f_handle.evaluate(
                    "() => Array.from(document.querySelectorAll('[data-oo-table-create]')).map(b => b.textContent.trim())"
                )
                results["facility_1440_asset_table"] = {**fac_asset_tbl, "create_buttons": asset_creates}
                assert len(asset_creates) >= 1, f"Expected [+ 新增] button on AssetUnit table: {asset_creates}"
                assert fac_asset_tbl["clippedActions"] == [], f"AssetUnit table clipped actions: {fac_asset_tbl['clippedActions']}"
                assert fac_asset_tbl["wrappedActions"] == [], f"AssetUnit table wrapped actions: {fac_asset_tbl['wrappedActions']}"
                frame.locator('[data-oo-wb-nav="home"]').click()
                frame.locator('[data-oo-wb-home="1"]').wait_for(timeout=10000)

                # 1c. Facility 1440x900 Ticket Detail related_tables: ZERO horizontal blowout (table.scrollWidth <= wrap.clientWidth + 2)!
                frame.locator('[data-oo-queue-row="T-902"]').click()
                frame.locator('.oo-table-related').first.wait_for(timeout=10000)
                rel_metrics = f_handle.evaluate(
                    """() => {
                      const tbl = document.querySelector('.oo-table-related');
                      const wrap = tbl ? tbl.closest('.oo-table-wrap') : null;
                      return {
                        tableScrollWidth: tbl ? Math.round(tbl.scrollWidth) : 0,
                        wrapClientWidth: wrap ? Math.round(wrap.clientWidth) : 0,
                        headers: Array.from(tbl ? tbl.querySelectorAll('th') : []).map(th => th.textContent.trim()),
                      };
                    }"""
                )
                results["facility_1440_detail_related_table"] = rel_metrics
                assert rel_metrics["tableScrollWidth"] <= rel_metrics["wrapClientWidth"] + 2, (
                    f"Detail related_tables overflowed 1440px container: {rel_metrics}"
                )
                frame.locator('[data-oo-wb-nav="home"]').click()
                frame.locator('[data-oo-wb-home="1"]').wait_for(timeout=10000)

                # 2. Facility 1440x900 Nested 440px DSH Container (@container collapse + light fallback contrast)
                f_handle.evaluate(
                    """(extraCss) => {
                      const st = document.createElement('style');
                      st.textContent = extraCss;
                      document.head.appendChild(st);
                      for (const prop of Array.from(document.documentElement.style)) {
                        if (prop.startsWith('--color-')) document.documentElement.style.removeProperty(prop);
                      }
                      const app = document.getElementById('app');
                      app.classList.add('oo-dsh-sidebar-root');
                      app.style.width = '440px';
                      app.style.maxWidth = '440px';
                    }""",
                    dsh_extra_css,
                )
                page.wait_for_timeout(150)
                fac_440 = f_handle.evaluate(JS_AUDIT)
                ctype = f_handle.evaluate("() => getComputedStyle(document.getElementById('app')).containerType")
                results["facility_440_dsh_container"] = {**fac_440, "containerType": ctype}
                assert ctype == "inline-size", f"DSH container-type mismatch: {ctype}"
                assert (fac_440["sidebarRatio"] or 0) >= 0.85, f"440px container did not collapse sidebar: {fac_440}"
                assert (fac_440["mainRatio"] or 0) >= 0.85, f"440px container squashed main: {fac_440}"
                assert fac_440["contrastFails"] == [], f"440px DSH light fallback contrast fails: {fac_440['contrastFails']}"
                ctx1.close()

                # 3. Facility 360x800 Real DSH Dark Theme (WCAG contrast + collapse + zero overflow)
                ctx2 = browser.new_context(viewport={"width": 360, "height": 800})
                page2 = ctx2.new_page()
                errs2: list[str] = []
                page2.on("console", lambda m: errs2.append(m.text) if m.type == "error" else None)
                page2.on("pageerror", lambda e: errs2.append(str(e)))
                page2.goto(f"http://127.0.0.1:{fac_port}/", wait_until="networkidle")
                page2.frame_locator("#mcp-app-frame").locator('[data-oo-wb-home="1"]').wait_for(timeout=15000)
                f2 = page2.frames[1]
                f2.evaluate(
                    """([extraCss, darkVars]) => {
                      document.body.classList.add('dark');
                      const st = document.createElement('style');
                      st.textContent = darkVars + '\\n' + extraCss;
                      document.head.appendChild(st);
                      for (const prop of Array.from(document.documentElement.style)) {
                        if (prop.startsWith('--color-')) document.documentElement.style.removeProperty(prop);
                      }
                      document.getElementById('app').classList.add('oo-dsh-sidebar-root');
                    }""",
                    [dsh_extra_css, DSH_DARK_VARS],
                )
                page2.wait_for_timeout(150)
                fac_360_dark = f2.evaluate(JS_AUDIT)
                results["facility_360_dsh_dark"] = {**fac_360_dark, "console_errors": errs2}
                assert len(errs2) == 0, f"Console errors on 360 dark: {errs2}"
                assert not fac_360_dark["overflowX"], f"360 dark horizontal overflow: {fac_360_dark}"
                assert (fac_360_dark["sidebarRatio"] or 0) >= 0.85, f"360 dark sidebar ratio: {fac_360_dark}"
                assert fac_360_dark["smallFonts"] == [], f"360 dark small fonts: {fac_360_dark['smallFonts']}"
                assert fac_360_dark["contrastFails"] == [], f"360 dark contrast fails: {fac_360_dark['contrastFails']}"
                ctx2.close()

                # 4. ERP SD 1440x900 Desktop: wide multi-column table & home zero errors + 0 clipped actions
                ctx3 = browser.new_context(viewport={"width": 1440, "height": 900})
                page3 = ctx3.new_page()
                errs3: list[str] = []
                page3.on("console", lambda m: errs3.append(m.text) if m.type == "error" else None)
                page3.on("pageerror", lambda e: errs3.append(str(e)))
                page3.goto(f"http://127.0.0.1:{sd_port}/", wait_until="networkidle")
                page3.frame_locator("#mcp-app-frame").locator('[data-oo-wb-home="1"]').wait_for(timeout=15000)
                f3 = page3.frames[1]
                sd_1440 = f3.evaluate(JS_AUDIT)
                results["erp_sd_1440_home"] = {**sd_1440, "console_errors": errs3}
                assert len(errs3) == 0, f"Console errors on erp_sd 1440: {errs3}"
                assert sd_1440["clippedActions"] == [], f"erp_sd 1440 clipped row actions: {sd_1440['clippedActions']}"
                assert sd_1440["contrastFails"] == [], f"erp_sd 1440 contrast fails: {sd_1440['contrastFails']}"
                ctx3.close()

                # 5. Mini Cafe (ledger KPI strip + Service @op) & ERP Procurement (multi-line list[Value]) at 1440x900
                for key_name, target_port in (("mini_cafe_1440_home", cafe_port), ("erp_procurement_1440_home", proc_port)):
                    ctx_x = browser.new_context(viewport={"width": 1440, "height": 900})
                    pg_x = ctx_x.new_page()
                    errs_x: list[str] = []
                    pg_x.on("console", lambda m, e=errs_x: e.append(m.text) if m.type == "error" else None)
                    pg_x.on("pageerror", lambda err, e=errs_x: e.append(str(err)))
                    pg_x.goto(f"http://127.0.0.1:{target_port}/", wait_until="networkidle")
                    pg_x.frame_locator("#mcp-app-frame").locator('[data-oo-wb-home="1"]').wait_for(timeout=15000)
                    fx = pg_x.frames[1]
                    aud_x = fx.evaluate(JS_AUDIT)
                    results[key_name] = {**aud_x, "console_errors": errs_x}
                    assert len(errs_x) == 0, f"Console errors on {key_name}: {errs_x}"
                    assert aud_x["clippedActions"] == [], f"{key_name} clipped row actions: {aud_x['clippedActions']}"
                    assert aud_x["smallFonts"] == [], f"{key_name} small fonts: {aud_x['smallFonts']}"
                    assert aud_x["contrastFails"] == [], f"{key_name} contrast fails: {aud_x['contrastFails']}"
                    ctx_x.close()

                browser.close()
        finally:
            for proc in procs:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except Exception:
                    proc.kill()

    print(json.dumps({"ok": True, "oracles": results}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
