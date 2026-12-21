/**
 * Bidirectional Focus Synchronization (Right <-> Left) & Dirty-Form Guard
 * for OpenOntology M0 4-Card Workbench (shared by Antigravity MCP App & DSH Sidebar).
 */

export function buildModelFocusContext(card) {
  if (!card || typeof card !== "object") return { signature: "", text: "" };
  const actor = card.actor || {};
  const p = card.payload || {};
  const mode = card.mode === "sandbox" ? "sandbox" : "live";
  const modeZh = mode === "sandbox" ? "沙盘模式 (sandbox)" : "正式库 (live)";
  const sid = String(card.session_id || "");
  const onto = String(card.ontology || "");
  const role = String(actor.role || "");
  const actorId = String(actor.actor_id || "");
  const dispName = String(actor.display_name || "");
  const rls = actor.rls_tags && typeof actor.rls_tags === "object" && Object.keys(actor.rls_tags).length > 0
    ? JSON.stringify(actor.rls_tags)
    : "";

  const lines = [
    "[OpenOntology 右侧工作台当前焦点]",
    `- session_id: ${sid || "(未绑定)"} | 模式: ${modeZh} | 本体: ${onto || "未知"}`,
    `- 岗位/身份: ${role || "未知"}${dispName ? ` (${dispName})` : ""}${actorId ? ` [${actorId}]` : ""}${rls ? ` | RLS: ${rls}` : ""}`,
  ];

  let focusKey = `${sid}|${mode}|${card.card_type}|${card.card_id || ""}`;
  if (card.card_type === "entity") {
    const view = p.view || "detail";
    const et = String(p.entity_type || "");
    if (view === "detail") {
      const pkf = String(p.primary_key_field || "id");
      const pk = p.primary_key !== undefined && p.primary_key !== null ? String(p.primary_key) : "";
      const st = p.fsm && p.fsm.current ? String(p.fsm.current) : "";
      const avail = Array.isArray(p.available_actions)
        ? p.available_actions.map((a) => a && a.action).filter(Boolean).slice(0, 8)
        : [];
      lines.push(`- 视图: 业务单据详情 | 对象: ${et} (${pkf}=${pk})${st ? ` | 当前状态: ${st}` : ""}`);
      if (avail.length > 0) lines.push(`- 当前可执行动作: ${avail.join(", ")}`);
      focusKey += `|${et}:${pk}:${st}`;
    } else if (view === "table") {
      const cnt = p.total_count ?? p.count ?? (Array.isArray(p.rows) ? p.rows.length : 0);
      const q = p.search ? ` | 搜索: ${p.search}` : "";
      const flt = p.applied_filters && Object.keys(p.applied_filters).length > 0 ? ` | 筛选: ${JSON.stringify(p.applied_filters)}` : "";
      lines.push(`- 视图: 业务台账列表 | 对象: ${et} | 记录数: ${cnt}${q}${flt}`);
      focusKey += `|tbl:${et}:${cnt}:${p.search || ""}:${flt}`;
    } else {
      lines.push(`- 视图: 聚合统计 | 对象: ${et}`);
      focusKey += `|agg:${et}`;
    }
  } else if (card.card_type === "service") {
    const targetName = String((p.target && p.target.name) || card.title || "");
    const phase = String(p.phase || "");
    lines.push(`- 视图: 业务服务 | 目标: ${targetName} | 阶段: ${phase}`);
    if (p.error || phase === "rejected") {
      const code = (p.error && p.error.code) || "RULE_REJECTED";
      const msg = (p.error && p.error.message) || "触发业务规则拦截";
      lines.push(`- 拦截错误: [${code}] ${msg}`);
      focusKey += `|err:${code}:${msg}`;
    } else if (phase === "dry_run_preview") {
      if (p.params_hash || p.diff_hash) {
        lines.push(`- 预演校验哈希: params_hash=${p.params_hash || ""}, diff_hash=${p.diff_hash || ""}`);
      }
      focusKey += `|dr:${targetName}:${p.diff_hash || ""}`;
    } else if (phase === "committed") {
      lines.push(`- 已提交生效${p.run_id ? ` (run_id=${p.run_id})` : ""}`);
      focusKey += `|ok:${targetName}:${p.run_id || ""}`;
    } else {
      focusKey += `|svc:${targetName}:${phase}`;
    }
  } else if (card.card_type === "mailbox") {
    const cnt = p.inbox && typeof p.inbox.open_count === "number" ? p.inbox.open_count : 0;
    lines.push(`- 视图: 外部任务收件箱 | 待处理任务数: ${cnt}`);
    focusKey += `|mb:${cnt}`;
  } else {
    const cnt = p.inbox && typeof p.inbox.open_count === "number" ? p.inbox.open_count : 0;
    lines.push(`- 视图: 岗位工作台首页 | 待处理协作待办数: ${cnt}`);
    focusKey += `|role:${cnt}`;
  }
  lines.push("- 提示：如用户追问“这单/当前页面”相关问题，请优先基于上述 session_id、模式与焦点对象作答，切勿跨正式库/沙盘混用会话。");
  return { signature: focusKey, text: lines.join("\n") };
}

export function createFocusSyncManager({ state, bridge, extractToolPayload, onApplyRemoteCard, onPendingChange }) {
  let lastRightSig = "";
  let polling = false;
  let timerId = null;
  let cleanupListeners = null;

  function syncRightToLeft(card) {
    if (!card || !bridge || typeof bridge.updateModelContext !== "function") return;
    const { signature, text } = buildModelFocusContext(card);
    if (!signature || signature === lastRightSig) return;
    lastRightSig = signature;
    try {
      Promise.resolve(bridge.updateModelContext(text)).catch(() => {});
    } catch {
      // Silent best-effort context sync
    }
  }

  function handleRemoteCard(card, focusSeq, { fromAgent = false } = {}) {
    if (!card) return;
    if (typeof focusSeq === "number" && focusSeq > (state.focusSeq || 0)) {
      state.focusSeq = focusSeq;
    }
    if (state.currentCard && card.card_id && state.currentCard.card_id === card.card_id) {
      return;
    }
    if (fromAgent && state.isFormDirty && state.currentCard) {
      state.pendingRemoteCard = card;
      if (typeof onPendingChange === "function") onPendingChange();
      return;
    }
    onApplyRemoteCard(card);
  }

  async function pollFocus() {
    if (polling || !bridge || typeof bridge.callServerTool !== "function") return null;
    polling = true;
    try {
      const res = await bridge.callServerTool({
        name: "get_workbench_focus",
        arguments: {
          session_id: state.activeSessionId || undefined,
          since_seq: state.focusSeq || 0,
          current_card_id: (state.currentCard && state.currentCard.card_id) || "",
        },
      });
      const parsed = extractToolPayload(res);
      if (parsed.sessions) state.sessions = parsed.sessions;
      const d = parsed.data || {};
      if (typeof d.focus_seq === "number" && d.focus_seq > (state.focusSeq || 0)) {
        state.focusSeq = d.focus_seq;
      }
      if (d.unchanged === false && parsed.card) {
        handleRemoteCard(parsed.card, d.focus_seq, { fromAgent: true });
      }
      return parsed;
    } catch {
      return null;
    } finally {
      polling = false;
    }
  }

  function startAutoPoll(win, doc, intervalMs = 2500) {
    stopAutoPoll();
    const w = win || (typeof window !== "undefined" ? window : null);
    const d = doc || (typeof document !== "undefined" ? document : null);
    const onWake = () => {
      if (!d || d.visibilityState !== "hidden") pollFocus();
    };
    if (w && typeof w.addEventListener === "function") w.addEventListener("focus", onWake);
    if (d && typeof d.addEventListener === "function") d.addEventListener("visibilitychange", onWake);
    if (intervalMs > 0) {
      timerId = setInterval(() => {
        if (!d || d.visibilityState !== "hidden") pollFocus();
      }, intervalMs);
    }
    cleanupListeners = () => {
      if (w && typeof w.removeEventListener === "function") w.removeEventListener("focus", onWake);
      if (d && typeof d.removeEventListener === "function") d.removeEventListener("visibilitychange", onWake);
    };
  }

  function stopAutoPoll() {
    if (timerId !== null) {
      clearInterval(timerId);
      timerId = null;
    }
    if (cleanupListeners) {
      cleanupListeners();
      cleanupListeners = null;
    }
  }

  return { syncRightToLeft, handleRemoteCard, pollFocus, startAutoPoll, stopAutoPoll };
}

export function renderPendingRemoteBar(el, state, onSwitch, onDismiss) {
  const pending = state.pendingRemoteCard;
  if (!pending) return null;
  const bar = el("div", "oo-status-banner");
  bar.setAttribute("data-oo-dirty-guard", "1");
  const title = pending.title || "最新业务卡片";
  bar.appendChild(el("span", "", `✨ 左侧助手更新了「${title}」（当前表单有未提交内容，已暂停自动覆盖）`));
  const acts = el("div", "oo-actions");
  const swBtn = el("button", "oo-btn oo-btn-primary", "切换查看");
  swBtn.type = "button";
  swBtn.addEventListener("click", () => onSwitch(pending));
  const keepBtn = el("button", "oo-btn", "继续编辑");
  keepBtn.type = "button";
  keepBtn.addEventListener("click", () => onDismiss());
  acts.append(swBtn, keepBtn);
  bar.appendChild(acts);
  return bar;
}

export function renderSessionBar(el, state, { formatActorRole, onSelect }) {
  const sBar = el("div", "oo-session-bar");
  sBar.appendChild(el("span", "oo-session-label", "切换岗位"));
  const active = state.sessions.find((s) => s.session_id === state.activeSessionId) || null;
  const activeOnto = active ? active.ontology || "" : "";
  const sameOnto = activeOnto ? state.sessions.filter((s) => (s.ontology || "") === activeOnto) : state.sessions;
  const otherOnto = activeOnto ? state.sessions.filter((s) => (s.ontology || "") !== activeOnto) : [];

  const baseLabel = (s, showOnto) => {
    const roleDisp = s.role_label || formatActorRole(s.role);
    const whoText = s.display_name ? `${s.display_name}（${roleDisp}）` : roleDisp;
    const pfx = s.surface === "mailbox" ? "📬 " : "👤 ";
    const modeSfx = s.mode === "sandbox" ? " · 沙盘" : "";
    const ontoName = s.ontology_label || s.ontology || "";
    const ontoPfx = showOnto && ontoName && !s.display_name ? `${ontoName} · ` : "";
    return { whoText, ontoName, text: `${pfx}${ontoPfx}${whoText}${modeSfx}` };
  };

  const countSame = new Map();
  for (const s of sameOnto) {
    const k = baseLabel(s, false).text;
    countSame.set(k, (countSame.get(k) || 0) + 1);
  }
  const countOther = new Map();
  for (const s of otherOnto) {
    const k = baseLabel(s, true).text;
    countOther.set(k, (countOther.get(k) || 0) + 1);
  }

  const makeBtn = (s, showOnto) => {
    const isActive = s.session_id === state.activeSessionId;
    const info = baseLabel(s, showOnto);
    const cmap = showOnto ? countOther : countSame;
    const dup = (cmap.get(info.text) || 0) > 1;
    const shortId = dup && s.session_id ? ` #${String(s.session_id).slice(-4)}` : "";
    const sBtn = el("button", isActive ? "oo-btn oo-btn-on" : "oo-btn", `${info.text}${shortId}`);
    sBtn.type = "button";
    sBtn.title = `${info.ontoName || s.ontology || ""} · ${info.whoText}`;
    sBtn.addEventListener("click", () => onSelect(s, info.whoText));
    return sBtn;
  };

  for (const s of sameOnto) sBar.appendChild(makeBtn(s, false));

  if (otherOnto.length > 0) {
    let open = false;
    const toggle = el("button", "oo-btn oo-btn-subtle", `📂 其他业务（${otherOnto.length}） ▸`);
    toggle.type = "button";
    const extraWrap = el("div", "oo-actions");
    extraWrap.style.display = "none";
    extraWrap.style.width = "100%";
    for (const s of otherOnto) extraWrap.appendChild(makeBtn(s, true));
    toggle.addEventListener("click", () => {
      open = !open;
      extraWrap.style.display = open ? "" : "none";
      toggle.textContent = `📂 其他业务（${otherOnto.length}） ${open ? "▾" : "▸"}`;
    });
    sBar.append(toggle, extraWrap);
  }
  return sBar;
}
