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
  lines.push(
    "- 权威焦点提示：如用户追问“这单/当前页面/下一步”，必须严格以本焦点块中最新的 session_id、岗位身份与当前展示对象编号为准查询作答；若该 session_id 与历史对话不同，说明用户已在右侧手动切换身份，严禁沿用旧对话的 session_id 或旧单据，亦不可跨正式库/沙盘混用会话。"
  );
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

  function handleRemoteCard(card, focusSeq, { fromAgent = false, fromPoll = false } = {}) {
    if (!card) return false;
    state.focusSeqBySession = state.focusSeqBySession || {};
    const sid = card.session_id || state.activeSessionId || "__default__";
    const prevSid = (state.currentCard && state.currentCard.session_id) || state.activeSessionId || "__default__";
    const switchingSession = Boolean(sid && prevSid && sid !== prevSid);
    const seqNum = typeof focusSeq === "number" && focusSeq > 0 ? focusSeq : 0;
    const sessionPrevSeq = state.focusSeqBySession[sid] || 0;
    if (seqNum > 0) {
      // Only enforce monotonic focus_seq drop during background polling (or same-session strictly older seq);
      // NEVER drop an explicit session switch (!fromPoll) just because a different session had a higher global seq!
      if (fromPoll && seqNum < sessionPrevSeq) return false;
      if (fromPoll && seqNum <= sessionPrevSeq && !switchingSession && state.currentCard) return false;
      if (!fromPoll && !switchingSession && seqNum < sessionPrevSeq) return false;
    }
    if (state.currentCard && card.card_id && state.currentCard.card_id === card.card_id && !switchingSession) {
      if (seqNum > sessionPrevSeq) state.focusSeqBySession[sid] = seqNum;
      if (seqNum > 0) state.focusSeq = Math.max(state.focusSeqBySession[sid] || 0, seqNum);
      return false;
    }
    const inProtectedConfirm = Boolean(
      fromPoll &&
      state.currentCard &&
      state.currentCard.card_type === "service" &&
      state.currentCard.payload &&
      state.currentCard.payload.phase === "dry_run_preview"
    );
    if (fromAgent && (state.isFormDirty || inProtectedConfirm) && state.currentCard) {
      state.pendingRemoteCard = card;
      state.pendingRemoteFocusSeq = seqNum;
      state.pendingRemoteSessionId = sid;
      if (typeof onPendingChange === "function") onPendingChange();
      return false;
    }
    if (seqNum > 0) {
      state.focusSeqBySession[sid] = Math.max(sessionPrevSeq, seqNum);
      state.focusSeq = state.focusSeqBySession[sid];
    } else if (switchingSession) {
      state.focusSeq = state.focusSeqBySession[sid] || 0;
    }
    onApplyRemoteCard(card);
    return true;
  }

  async function pollFocus() {
    if (polling || state._inFlightRpc > 0 || state.loadingText || state._societyOpen || !bridge || typeof bridge.callServerTool !== "function") return null;
    polling = true;
    try {
      state.focusSeqBySession = state.focusSeqBySession || {};
      const curSid = state.activeSessionId || (state.currentCard && state.currentCard.session_id) || "";
      const sinceSeq = curSid ? (state.focusSeqBySession[curSid] || state.focusSeq || 0) : (state.focusSeq || 0);
      const res = await bridge.callServerTool({
        name: "get_workbench_focus",
        arguments: {
          session_id: curSid || undefined,
          since_seq: sinceSeq,
          current_card_id: (state.currentCard && state.currentCard.card_id) || "",
        },
      });
      const parsed = extractToolPayload(res);
      if (parsed.sessions) state.sessions = parsed.sessions;
      const d = parsed.data || {};
      if (d.switcher_mode) state.switcherMode = d.switcher_mode;
      if (d.unchanged === false && parsed.card) {
        handleRemoteCard(parsed.card, d.focus_seq, { fromAgent: true, fromPoll: true });
      } else if (typeof d.focus_seq === "number" && d.focus_seq > sinceSeq) {
        const targetSid = (parsed.card && parsed.card.session_id) || curSid || "__default__";
        state.focusSeqBySession[targetSid] = Math.max(state.focusSeqBySession[targetSid] || 0, d.focus_seq);
        if (!curSid || targetSid === curSid) state.focusSeq = state.focusSeqBySession[targetSid];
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

const _MAILBOX_PERSON_KEYS = [
  "technician_name", "assignee_name", "assignee", "handler", "operator", "worker_name", "owner_name", "staff_name",
];

export function extractMailboxAssignee(wi) {
  if (!wi || typeof wi !== "object") return "";
  if (wi.assignee_label && String(wi.assignee_label).trim()) return String(wi.assignee_label).trim();
  const pl = wi.payload && typeof wi.payload === "object" ? wi.payload : {};
  for (const k of _MAILBOX_PERSON_KEYS) {
    if (pl[k] && String(pl[k]).trim()) return String(pl[k]).trim();
  }
  if (wi.claimed_by_label && String(wi.claimed_by_label).trim()) return String(wi.claimed_by_label).trim();
  return "";
}

export function mountMailboxAssigneeList(el, clearNode, container, items, renderItem) {
  const counts = new Map();
  for (const wi of items) {
    const who = extractMailboxAssignee(wi);
    if (who) counts.set(who, (counts.get(who) || 0) + 1);
  }
  const people = Array.from(counts.keys());
  if (people.length < 2) {
    for (const wi of items) container.appendChild(renderItem(wi));
    return;
  }
  let selected = "";
  const filterBar = el("div", "oo-actions");
  filterBar.setAttribute("data-oo-mailbox-filter", "1");
  const listWrap = el("div", "oo-mailbox-filtered-list");
  const repaint = () => {
    clearNode(filterBar);
    clearNode(listWrap);
    filterBar.appendChild(el("span", "oo-session-label", "按人员筛选"));
    const mk = (val, text) => {
      const b = el("button", selected === val ? "oo-btn oo-btn-on" : "oo-btn", text);
      b.type = "button";
      b.addEventListener("click", () => { selected = val; repaint(); });
      return b;
    };
    filterBar.appendChild(mk("", `全部（${items.length}）`));
    for (const p of people) filterBar.appendChild(mk(p, `${p}（${counts.get(p)}）`));
    const visible = selected ? items.filter((wi) => extractMailboxAssignee(wi) === selected) : items;
    if (visible.length === 0) listWrap.appendChild(el("div", "oo-kv", "该人员名下暂无待办任务"));
    else for (const wi of visible) listWrap.appendChild(renderItem(wi));
  };
  repaint();
  container.append(filterBar, listWrap);
}

const _APPROVAL_BOOL_KEYS = new Set(["approved", "is_approved", "pass", "passed", "agree", "accepted", "accept", "confirmed"]);

export function findQuickApprovalBoolKey(resultSchema) {
  if (!resultSchema || typeof resultSchema !== "object" || !resultSchema.properties) return null;
  const props = resultSchema.properties;
  const req = new Set(Array.isArray(resultSchema.required) ? resultSchema.required : []);
  let boolKey = null;
  for (const [k, s] of Object.entries(props)) {
    if (s && s.type === "boolean" && _APPROVAL_BOOL_KEYS.has(k.toLowerCase())) {
      boolKey = k;
    } else if (req.has(k) && (s?.default === undefined || s?.default === null)) {
      return null; // Has another mandatory non-boolean field -> must use full form
    }
  }
  return boolKey;
}

export function buildQuickApproveButton(el, wi, sid, invokeServerTool) {
  if (!wi || wi.status !== "OPEN" || !wi.item_id) return null;
  const boolKey = findQuickApprovalBoolKey(wi.result_schema);
  if (!boolKey) return null;
  const btn = el("button", "oo-btn oo-btn-primary", "⚡ 一键同意");
  btn.type = "button";
  btn.setAttribute("data-oo-quick-approve", wi.item_id);
  let inFlight = false;
  btn.addEventListener("click", async () => {
    if (inFlight || btn.disabled) return;
    inFlight = true;
    btn.disabled = true;
    try {
      const startRes = await invokeServerTool(
        "work_items",
        { session_id: sid, op: "start", item_id: wi.item_id },
        `正在接单并审批同意「${wi.item_id}」...`
      );
      if (!startRes || startRes.ok === false || startRes.error) return;
      const compRes = await invokeServerTool(
        "work_items",
        {
          session_id: sid,
          op: "complete",
          item_id: wi.item_id,
          resolution: "审批通过",
          result_payload: { [boolKey]: true },
        },
        `正在提交「${wi.item_id}」审批结果...`
      );
      if (!compRes || compRes.ok === false || compRes.error) {
        // Auto-release back to OPEN so a failed SoD/invariant check never leaves the task stranded IN_PROGRESS
        try {
          await invokeServerTool(
            "work_items",
            { session_id: sid, op: "release", item_id: wi.item_id },
            "",
            { silent: true }
          );
        } catch {
          // Best-effort rollback
        }
      }
    } finally {
      inFlight = false;
      btn.disabled = false;
    }
  });
  return btn;
}

const _UNSUBMITTED_DRAFT_STATES = new Set(["draft", "new", "cancelled", "canceled", "void", "voided", "rejected"]);

export function formatSandboxSyncDisplay(cardMode, fieldName, rawValue, entityStatus = "") {
  if (cardMode !== "sandbox" || !fieldName) return null;
  const stLow = String(entityStatus || "").trim().toLowerCase();
  if (stLow && _UNSUBMITTED_DRAFT_STATES.has(stLow)) return null;
  const low = String(rawValue || "").trim().toLowerCase();
  if (low === "sandbox_intercepted" || low === "intercepted") {
    return { text: "🧪 沙盘隔离（未外发）", pillCls: "oo-pill oo-pill-info" };
  }
  if (/sync_status$/i.test(String(fieldName)) && (low === "pending" || low === "待同步" || low === "unsynced")) {
    return { text: "🧪 沙盘隔离（未外发）", pillCls: "oo-pill oo-pill-info" };
  }
  return null;
}
