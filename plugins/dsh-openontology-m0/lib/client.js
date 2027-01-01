window.__ModuleLoader__.load({
  id: "dsh-openontology-m0",
  factory: (hostRequire) => {
    var module = { exports: {} };
    var exports = module.exports;
var __defProp = Object.defineProperty;
var __getOwnPropNames = Object.getOwnPropertyNames;
var __getOwnPropDesc = Object.getOwnPropertyDescriptor;
var __hasOwnProp = Object.prototype.hasOwnProperty;
function __accessProp(key) {
  return this[key];
}
var __toCommonJS = (from) => {
  var entry = (__moduleCache ??= new WeakMap).get(from), desc;
  if (entry)
    return entry;
  entry = __defProp({}, "__esModule", { value: true });
  if (from && typeof from === "object" || typeof from === "function") {
    for (var key of __getOwnPropNames(from))
      if (!__hasOwnProp.call(entry, key))
        __defProp(entry, key, {
          get: __accessProp.bind(from, key),
          enumerable: !(desc = __getOwnPropDesc(from, key)) || desc.enumerable
        });
  }
  __moduleCache.set(from, entry);
  return entry;
};
var __moduleCache;
var __returnValue = (v) => v;
function __exportSetter(name, newValue) {
  this[name] = __returnValue.bind(null, newValue);
}
var __export = (target, all) => {
  for (var name in all)
    __defProp(target, name, {
      get: all[name],
      enumerable: true,
      configurable: true,
      set: __exportSetter.bind(all, name)
    });
};

// src/client.js
var exports_client = {};
__export(exports_client, {
  submitPromptToDshComposer: () => submitPromptToDshComposer,
  renderCardElement: () => renderCardElement,
  processed: () => processed,
  processBlock: () => processBlock,
  name: () => name,
  ensureStyles: () => ensureStyles,
  createDshBridge: () => createDshBridge,
  apply: () => apply,
  WORKBENCH_TAB_KIND: () => WORKBENCH_TAB_KIND,
  WORKBENCH_TAB_ID: () => WORKBENCH_TAB_ID,
  VERSION: () => VERSION
});
module.exports = __toCommonJS(exports_client);

// ../antigravity-openontology/ui/src/focus_sync.js
function buildModelFocusContext(card) {
  if (!card || typeof card !== "object")
    return { signature: "", text: "" };
  const actor = card.actor || {};
  const p = card.payload || {};
  const mode = card.mode === "sandbox" ? "sandbox" : "live";
  const modeZh = mode === "sandbox" ? "沙盘模式 (sandbox)" : "正式库 (live)";
  const sid = String(card.session_id || "");
  const onto = String(card.ontology || "");
  const role = String(actor.role || "");
  const actorId = String(actor.actor_id || "");
  const dispName = String(actor.display_name || "");
  const rls = actor.rls_tags && typeof actor.rls_tags === "object" && Object.keys(actor.rls_tags).length > 0 ? JSON.stringify(actor.rls_tags) : "";
  const lines = [
    "[OpenOntology 右侧工作台当前焦点]",
    `- session_id: ${sid || "(未绑定)"} | 模式: ${modeZh} | 本体: ${onto || "未知"}`,
    `- 岗位/身份: ${role || "未知"}${dispName ? ` (${dispName})` : ""}${actorId ? ` [${actorId}]` : ""}${rls ? ` | RLS: ${rls}` : ""}`
  ];
  let focusKey = `${sid}|${mode}|${card.card_type}|${card.card_id || ""}`;
  if (card.card_type === "entity") {
    const view = p.view || "detail";
    const et = String(p.entity_type || "");
    if (view === "detail") {
      const pkf = String(p.primary_key_field || "id");
      const pk = p.primary_key !== undefined && p.primary_key !== null ? String(p.primary_key) : "";
      const st = p.fsm && p.fsm.current ? String(p.fsm.current) : "";
      const avail = Array.isArray(p.available_actions) ? p.available_actions.map((a) => a && a.action).filter(Boolean).slice(0, 8) : [];
      lines.push(`- 视图: 业务单据详情 | 对象: ${et} (${pkf}=${pk})${st ? ` | 当前状态: ${st}` : ""}`);
      if (avail.length > 0)
        lines.push(`- 当前可执行动作: ${avail.join(", ")}`);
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
    const targetName = String(p.target && p.target.name || card.title || "");
    const phase = String(p.phase || "");
    lines.push(`- 视图: 业务服务 | 目标: ${targetName} | 阶段: ${phase}`);
    if (p.error || phase === "rejected") {
      const code = p.error && p.error.code || "RULE_REJECTED";
      const msg = p.error && p.error.message || "触发业务规则拦截";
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
  lines.push("- 权威焦点提示：如用户追问“这单/当前页面/下一步”，必须严格以本焦点块中最新的 session_id、岗位身份与当前展示对象编号为准查询作答；若该 session_id 与历史对话不同，说明用户已在右侧手动切换身份，严禁沿用旧对话的 session_id 或旧单据，亦不可跨正式库/沙盘混用会话。");
  return { signature: focusKey, text: lines.join(`
`) };
}
function createFocusSyncManager({ state, bridge, extractToolPayload, onApplyRemoteCard, onPendingChange }) {
  let lastRightSig = "";
  let polling = false;
  let timerId = null;
  let cleanupListeners = null;
  function syncRightToLeft(card) {
    if (!card || !bridge || typeof bridge.updateModelContext !== "function")
      return;
    const { signature, text } = buildModelFocusContext(card);
    if (!signature || signature === lastRightSig)
      return;
    lastRightSig = signature;
    try {
      Promise.resolve(bridge.updateModelContext(text)).catch(() => {});
    } catch {}
  }
  function handleRemoteCard(card, focusSeq, { fromAgent = false, fromPoll = false } = {}) {
    if (!card)
      return false;
    state.focusSeqBySession = state.focusSeqBySession || {};
    const sid = card.session_id || state.activeSessionId || "__default__";
    const prevSid = state.currentCard && state.currentCard.session_id || state.activeSessionId || "__default__";
    const switchingSession = Boolean(sid && prevSid && sid !== prevSid);
    const seqNum = typeof focusSeq === "number" && focusSeq > 0 ? focusSeq : 0;
    const sessionPrevSeq = state.focusSeqBySession[sid] || 0;
    if (seqNum > 0) {
      if (fromPoll && seqNum < sessionPrevSeq)
        return false;
      if (fromPoll && seqNum <= sessionPrevSeq && !switchingSession && state.currentCard)
        return false;
      if (!fromPoll && !switchingSession && seqNum < sessionPrevSeq)
        return false;
    }
    if (state.currentCard && card.card_id && state.currentCard.card_id === card.card_id && !switchingSession) {
      if (seqNum > sessionPrevSeq)
        state.focusSeqBySession[sid] = seqNum;
      if (seqNum > 0)
        state.focusSeq = Math.max(state.focusSeqBySession[sid] || 0, seqNum);
      return false;
    }
    const inProtectedConfirm = Boolean(fromPoll && state.currentCard && state.currentCard.card_type === "service" && state.currentCard.payload && state.currentCard.payload.phase === "dry_run_preview");
    if (fromAgent && (state.isFormDirty || inProtectedConfirm) && state.currentCard) {
      state.pendingRemoteCard = card;
      state.pendingRemoteFocusSeq = seqNum;
      state.pendingRemoteSessionId = sid;
      if (typeof onPendingChange === "function")
        onPendingChange();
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
    if (polling || state._inFlightRpc > 0 || state.loadingText || state._societyOpen || !bridge || typeof bridge.callServerTool !== "function")
      return null;
    polling = true;
    try {
      state.focusSeqBySession = state.focusSeqBySession || {};
      const curSid = state.activeSessionId || state.currentCard && state.currentCard.session_id || "";
      const sinceSeq = curSid ? state.focusSeqBySession[curSid] || state.focusSeq || 0 : state.focusSeq || 0;
      const res = await bridge.callServerTool({
        name: "get_workbench_focus",
        arguments: {
          session_id: curSid || undefined,
          since_seq: sinceSeq,
          current_card_id: state.currentCard && state.currentCard.card_id || ""
        }
      });
      const parsed = extractToolPayload(res);
      if (parsed.sessions)
        state.sessions = parsed.sessions;
      const d = parsed.data || {};
      if (d.switcher_mode)
        state.switcherMode = d.switcher_mode;
      if (d.unchanged === false && parsed.card) {
        handleRemoteCard(parsed.card, d.focus_seq, { fromAgent: true, fromPoll: true });
      } else if (typeof d.focus_seq === "number" && d.focus_seq > sinceSeq) {
        const targetSid = parsed.card && parsed.card.session_id || curSid || "__default__";
        state.focusSeqBySession[targetSid] = Math.max(state.focusSeqBySession[targetSid] || 0, d.focus_seq);
        if (!curSid || targetSid === curSid)
          state.focusSeq = state.focusSeqBySession[targetSid];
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
      if (!d || d.visibilityState !== "hidden")
        pollFocus();
    };
    if (w && typeof w.addEventListener === "function")
      w.addEventListener("focus", onWake);
    if (d && typeof d.addEventListener === "function")
      d.addEventListener("visibilitychange", onWake);
    if (intervalMs > 0) {
      timerId = setInterval(() => {
        if (!d || d.visibilityState !== "hidden")
          pollFocus();
      }, intervalMs);
    }
    cleanupListeners = () => {
      if (w && typeof w.removeEventListener === "function")
        w.removeEventListener("focus", onWake);
      if (d && typeof d.removeEventListener === "function")
        d.removeEventListener("visibilitychange", onWake);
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
function renderPendingRemoteBar(el, state, onSwitch, onDismiss) {
  const pending = state.pendingRemoteCard;
  if (!pending)
    return null;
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
var _MAILBOX_PERSON_KEYS = [
  "technician_name",
  "assignee_name",
  "assignee",
  "handler",
  "operator",
  "worker_name",
  "owner_name",
  "staff_name"
];
function extractMailboxAssignee(wi) {
  if (!wi || typeof wi !== "object")
    return "";
  if (wi.assignee_label && String(wi.assignee_label).trim())
    return String(wi.assignee_label).trim();
  const pl = wi.payload && typeof wi.payload === "object" ? wi.payload : {};
  for (const k of _MAILBOX_PERSON_KEYS) {
    if (pl[k] && String(pl[k]).trim())
      return String(pl[k]).trim();
  }
  if (wi.claimed_by_label && String(wi.claimed_by_label).trim())
    return String(wi.claimed_by_label).trim();
  return "";
}
function mountMailboxAssigneeList(el, clearNode, container, items, renderItem) {
  const counts = new Map;
  for (const wi of items) {
    const who = extractMailboxAssignee(wi);
    if (who)
      counts.set(who, (counts.get(who) || 0) + 1);
  }
  const people = Array.from(counts.keys());
  if (people.length < 2) {
    for (const wi of items)
      container.appendChild(renderItem(wi));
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
      b.addEventListener("click", () => {
        selected = val;
        repaint();
      });
      return b;
    };
    filterBar.appendChild(mk("", `全部（${items.length}）`));
    for (const p of people)
      filterBar.appendChild(mk(p, `${p}（${counts.get(p)}）`));
    const visible = selected ? items.filter((wi) => extractMailboxAssignee(wi) === selected) : items;
    if (visible.length === 0)
      listWrap.appendChild(el("div", "oo-kv", "该人员名下暂无待办任务"));
    else
      for (const wi of visible)
        listWrap.appendChild(renderItem(wi));
  };
  repaint();
  container.append(filterBar, listWrap);
}
var _APPROVAL_BOOL_KEYS = new Set(["approved", "is_approved", "pass", "passed", "agree", "accepted", "accept", "confirmed"]);
function findQuickApprovalBoolKey(resultSchema) {
  if (!resultSchema || typeof resultSchema !== "object" || !resultSchema.properties)
    return null;
  const props = resultSchema.properties;
  const req = new Set(Array.isArray(resultSchema.required) ? resultSchema.required : []);
  let boolKey = null;
  for (const [k, s] of Object.entries(props)) {
    if (s && s.type === "boolean" && _APPROVAL_BOOL_KEYS.has(k.toLowerCase())) {
      boolKey = k;
    } else if (req.has(k) && (s?.default === undefined || s?.default === null)) {
      return null;
    }
  }
  return boolKey;
}
function buildQuickApproveButton(el, wi, sid, invokeServerTool) {
  if (!wi || wi.status !== "OPEN" || !wi.item_id)
    return null;
  const boolKey = findQuickApprovalBoolKey(wi.result_schema);
  if (!boolKey)
    return null;
  const btn = el("button", "oo-btn oo-btn-primary", "⚡ 一键同意");
  btn.type = "button";
  btn.setAttribute("data-oo-quick-approve", wi.item_id);
  let inFlight = false;
  btn.addEventListener("click", async () => {
    if (inFlight || btn.disabled)
      return;
    inFlight = true;
    btn.disabled = true;
    try {
      const startRes = await invokeServerTool("work_items", { session_id: sid, op: "start", item_id: wi.item_id }, `正在接单并审批同意「${wi.item_id}」...`);
      if (!startRes || startRes.ok === false || startRes.error)
        return;
      const compRes = await invokeServerTool("work_items", {
        session_id: sid,
        op: "complete",
        item_id: wi.item_id,
        resolution: "审批通过",
        result_payload: { [boolKey]: true }
      }, `正在提交「${wi.item_id}」审批结果...`);
      if (!compRes || compRes.ok === false || compRes.error) {
        try {
          await invokeServerTool("work_items", { session_id: sid, op: "release", item_id: wi.item_id }, "", { silent: true });
        } catch {}
      }
    } finally {
      inFlight = false;
      btn.disabled = false;
    }
  });
  return btn;
}
var _UNSUBMITTED_DRAFT_STATES = new Set(["draft", "new", "cancelled", "canceled", "void", "voided", "rejected"]);
function formatSandboxSyncDisplay(cardMode, fieldName, rawValue, entityStatus = "") {
  if (cardMode !== "sandbox" || !fieldName)
    return null;
  const stLow = String(entityStatus || "").trim().toLowerCase();
  if (stLow && _UNSUBMITTED_DRAFT_STATES.has(stLow))
    return null;
  const low = String(rawValue || "").trim().toLowerCase();
  if (low === "sandbox_intercepted" || low === "intercepted") {
    return { text: "\uD83E\uDDEA 沙盘隔离（未外发）", pillCls: "oo-pill oo-pill-info" };
  }
  if (/sync_status$/i.test(String(fieldName)) && (low === "pending" || low === "待同步" || low === "unsynced")) {
    return { text: "\uD83E\uDDEA 沙盘隔离（未外发）", pillCls: "oo-pill oo-pill-info" };
  }
  return null;
}

// ../antigravity-openontology/ui/src/switcher.js
var RECENT_STORAGE_KEY = "oo_m0_recent_identities_v1";
var MAX_RECENT = 4;
var AUTO_COLLAPSE_THRESHOLD = 5;
function loadRecentKeys(state) {
  if (Array.isArray(state._recentIdentities))
    return state._recentIdentities;
  try {
    const raw = globalThis.localStorage && globalThis.localStorage.getItem(RECENT_STORAGE_KEY);
    if (raw) {
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed)) {
        state._recentIdentities = parsed.slice(0, 20);
        return state._recentIdentities;
      }
    }
  } catch {}
  state._recentIdentities = [];
  return state._recentIdentities;
}
function recordRecentIdentity(state, item) {
  if (!item)
    return;
  const key = identityKey(item);
  if (!key)
    return;
  const list = loadRecentKeys(state).filter((x) => x !== key);
  list.unshift(key);
  state._recentIdentities = list.slice(0, 20);
  try {
    if (globalThis.localStorage) {
      globalThis.localStorage.setItem(RECENT_STORAGE_KEY, JSON.stringify(state._recentIdentities));
    }
  } catch {}
}
function canonicalRlsKey(rls) {
  if (!rls || typeof rls !== "object")
    return "";
  const keys = Object.keys(rls).filter((k) => rls[k] !== null && rls[k] !== undefined && String(rls[k]) !== "").sort();
  if (keys.length === 0)
    return "";
  return keys.map((k) => `${k}=${String(rls[k])}`).join("&");
}
function identityKey(item) {
  if (!item)
    return "";
  const onto = String(item.ontology || "");
  const wid = String(item.world_id || (item.mode === "sandbox" ? "sandbox" : "live"));
  const surf = String(item.surface || "role");
  const role = String(item.role || "");
  const aid = String(item.actor_id || "");
  const rls = canonicalRlsKey(item.rls_tags);
  return `${onto}|${wid}|${surf}|${role}|${aid}|${rls}`;
}
function worldDisplayLabel(worldId, mode, sandboxIndexMap, instanceLabel = "") {
  if (mode !== "sandbox" || worldId === "live") {
    if (worldId && String(worldId).startsWith("live:")) {
      const suffix = instanceLabel || String(worldId).slice(5);
      return suffix ? `正式库 · ${suffix}` : "正式库";
    }
    return "正式库";
  }
  const idx = sandboxIndexMap.get(worldId);
  if (sandboxIndexMap.size <= 1)
    return "沙盘演练";
  return idx ? `沙盘 #${idx}` : `沙盘 (${String(worldId).slice(-4)})`;
}
function isSyntheticDefaultActor(session) {
  const aid = String(session.actor_id || "");
  return aid.startsWith("m0:") || aid.startsWith("mailbox:") || aid.endsWith("_01") || !session.display_name || session.display_name === session.role_label;
}
function matchesQuery(entry, q) {
  if (!q)
    return true;
  const needle = q.toLowerCase();
  const hay = [
    entry.display_name || "",
    entry.role_label || "",
    entry.role || "",
    entry.actor_id || "",
    entry.rls_tags ? Object.values(entry.rls_tags).join(" ") : ""
  ].join(" ").toLowerCase();
  return hay.includes(needle);
}
function renderIdentitySwitcher(el, clearNode, state, { formatActorRole, onSwitchSession, onActivateIdentity, onLoadDirectory, onToggleBindings, onToggleSociety, onToggleStaffQueue, onCloseCounterChat, onToggleSop, onRefreshActive }) {
  const sessions = Array.isArray(state.sessions) ? state.sessions : [];
  const active = sessions.find((s) => s.session_id === state.activeSessionId) || sessions[0] || null;
  const switcherMode = state.switcherMode === "production" ? "production" : "directory";
  const roster = switcherMode === "directory" && state.identityRoster ? state.identityRoster : null;
  const host = el("div", "oo-switcher-wrap");
  host.setAttribute("data-oo-switcher-mode", switcherMode);
  if (state._counterChat && state._counterChat.open) {
    const chat = state._counterChat;
    const th = chat.thread || {};
    const mode = th.handler_mode || "human";
    const ctxBar = el("div", "oo-session-bar oo-switcher-bar oo-chat-topbar");
    ctxBar.setAttribute("data-oo-chat-topbar", "1");
    const targetName = chat.targetDisplayName || "对外柜台";
    const ctxLabel = chat.isPrivateChat ? `\uD83D\uDCAC ${targetName} · 个人私聊` : `\uD83D\uDCAC ${targetName} · ${chat.publicRoleLabel || "对外柜台"}`;
    ctxBar.appendChild(el("span", "oo-switcher-current", ctxLabel));
    ctxBar.appendChild(el("span", mode === "ai" ? "oo-badge oo-badge-role" : "oo-badge oo-badge-sandbox", mode === "ai" ? "\uD83E\uDD16 AI 接待" : "\uD83D\uDC64 人工接管"));
    const isRestrictedCaller = Boolean(active && (active.surface === "public" || active.surface === "mailbox") || state.currentCard && (state.currentCard.card_type === "mailbox" || state.currentCard.actor && state.currentCard.actor.role === "__public__"));
    if (switcherMode === "directory" && !isRestrictedCaller && Boolean(state.societyOverview) && typeof onToggleSociety === "function") {
      const socBtn = el("button", "oo-btn oo-switcher-society-btn", "\uD83C\uDF10 虚拟社会");
      socBtn.type = "button";
      socBtn.setAttribute("data-oo-society-toggle", "1");
      socBtn.addEventListener("click", () => onToggleSociety());
      ctxBar.appendChild(socBtn);
    }
    if (typeof onCloseCounterChat === "function") {
      const exitBtn = el("button", "oo-btn", "← 退出对话");
      exitBtn.type = "button";
      exitBtn.setAttribute("data-oo-chat-topbar-exit", "1");
      exitBtn.addEventListener("click", () => onCloseCounterChat());
      ctxBar.appendChild(exitBtn);
    }
    host.appendChild(ctxBar);
    return host;
  }
  const activeOnto = active && active.ontology || roster && roster.ontology || "";
  const activeWorldId = active && active.world_id || (active && active.mode === "sandbox" ? "sandbox" : "live");
  const buildSandboxMap = (onto) => {
    const m = new Map;
    let n = 0;
    for (const s of sessions) {
      if ((s.ontology || "") === onto && s.mode === "sandbox") {
        const wid = s.world_id || `sb_${String(s.session_id || "").slice(-6)}`;
        if (!m.has(wid)) {
          n += 1;
          m.set(wid, n);
        }
      }
    }
    return m;
  };
  const activeSbMap = buildSandboxMap(activeOnto);
  const bar = el("div", "oo-session-bar oo-switcher-bar");
  const curIsAgent = active && active.actor_type === "agent" || Boolean(state.currentCard && state.currentCard.actor && state.currentCard.actor.actor_type === "agent");
  const curIcon = active && active.surface === "mailbox" ? "\uD83D\uDCEC" : active && active.surface === "public" ? "\uD83C\uDF10" : active && active.role === "admin" ? "\uD83D\uDEE1" : curIsAgent ? "\uD83E\uDD16" : "\uD83D\uDC64";
  const curRoleDisp = active ? active.role_label || formatActorRole(active.role) : "未选择岗位";
  const curWho = active && active.display_name && active.display_name !== curRoleDisp ? `${active.display_name} · ${curRoleDisp}` : curRoleDisp;
  const cachedDash = active && state._dashboardBySession ? state._dashboardBySession[active.session_id] : null;
  const worldNameChip = cachedDash && cachedDash.worldDisplayName || active && (active.instance_label || active.ontology_label) || "";
  const showWorldPrefix = Boolean(cachedDash && worldNameChip && !curWho.startsWith(worldNameChip) && !(active && (active.surface === "public" || active.surface === "mailbox")));
  const curWorldText = active ? showWorldPrefix ? active.mode === "sandbox" ? "沙盘演练" : "正式库" : worldDisplayLabel(activeWorldId, active.mode, activeSbMap, active.instance_label || active.instance_id || "") : "";
  const curSpan = el("span", "oo-switcher-current", showWorldPrefix ? `${curIcon} ${worldNameChip} · ${curWho}` : `${curIcon} ${curWho}`);
  bar.appendChild(curSpan);
  const curIsFederated = Boolean(active && (active.is_federated || active.external_identity && String(active.external_identity).startsWith("world://")) || state.currentCard && state.currentCard.actor && state.currentCard.actor.external_identity && String(state.currentCard.actor.external_identity).startsWith("world://"));
  if (curIsFederated && !(active && (active.surface === "mailbox" || active.surface === "public"))) {
    bar.appendChild(el("span", "oo-badge oo-badge-federated", "\uD83C\uDF10 联邦主体"));
  }
  if (curIsAgent && !(active && (active.surface === "mailbox" || active.surface === "public"))) {
    bar.appendChild(el("span", "oo-badge oo-badge-role", "数字员工"));
  }
  const activeSurface = active && active.surface || (state.currentCard && state.currentCard.card_type === "mailbox" ? "mailbox" : "role");
  if (curWorldText && !(activeSurface === "public" && (!active || active.mode !== "sandbox"))) {
    const wCls = active && active.mode === "sandbox" ? "oo-badge oo-badge-sandbox" : "oo-badge oo-badge-live";
    bar.appendChild(el("span", wCls, curWorldText));
  }
  const managedPubRoles = state.currentCard && state.currentCard.payload && state.currentCard.payload.role && Array.isArray(state.currentCard.payload.role.managed_public_roles) ? state.currentCard.payload.role.managed_public_roles : cachedDash && Array.isArray(cachedDash.managedPublicRoles) ? cachedDash.managedPublicRoles : [];
  if (activeSurface === "role" && managedPubRoles.length > 0 && typeof onToggleStaffQueue === "function") {
    const waitingTotal = managedPubRoles.reduce((acc, m) => acc + (Number(m.waiting_count) || 0), 0);
    const qOpen = Boolean(state._staffQueue && state._staffQueue.open);
    const qLbl = qOpen ? "收起接待" : waitingTotal > 0 ? `\uD83D\uDCAC 接待队列 (${waitingTotal})` : "\uD83D\uDCAC 接待队列";
    const qBtn = el("button", "oo-btn oo-switcher-queue-btn" + (waitingTotal > 0 ? " oo-btn-primary" : ""), qLbl);
    qBtn.type = "button";
    qBtn.setAttribute("data-oo-staff-queue-toggle", "1");
    qBtn.addEventListener("click", () => onToggleStaffQueue());
    bar.appendChild(qBtn);
  }
  const activeSops = Array.isArray(state._activeRoleSops) ? state._activeRoleSops : [];
  const activeMem = state._activeRoleMemory && typeof state._activeRoleMemory === "object" ? state._activeRoleMemory : null;
  const hasMemContent = Boolean(activeMem && (Array.isArray(activeMem.available_docs_index) && activeMem.available_docs_index.length > 0 || Array.isArray(activeMem.caution_cases) && activeMem.caution_cases.length > 0 || activeMem.permissions && activeMem.permissions.can_create_doc_draft));
  const hasSituationDash = Boolean(cachedDash && activeSurface === "role");
  if (hasSituationDash && (activeSops.length > 0 || hasMemContent) && typeof onToggleSop === "function") {
    const sopBtn = el("button", "oo-btn oo-switcher-sop-btn" + (state._sopDrawerOpen ? " oo-btn-on" : ""), "? 岗位指引");
    sopBtn.type = "button";
    sopBtn.setAttribute("data-oo-sop-toggle", "1");
    sopBtn.addEventListener("click", () => onToggleSop());
    bar.appendChild(sopBtn);
  }
  if (hasSituationDash && typeof onRefreshActive === "function") {
    const refTopBtn = el("button", "oo-btn oo-switcher-refresh-btn", "↻ 刷新");
    refTopBtn.type = "button";
    refTopBtn.setAttribute("data-oo-topbar-refresh", "1");
    refTopBtn.addEventListener("click", () => onRefreshActive());
    bar.appendChild(refTopBtn);
  }
  if (activeSurface === "public" || activeSurface === "mailbox") {
    host.appendChild(bar);
    return host;
  }
  const canSwitch = switcherMode === "directory" || sessions.length > 1;
  if (!canSwitch) {
    host.appendChild(bar);
    return host;
  }
  const toggleBtn = el("button", "oo-btn oo-switcher-trigger", "切换身份 ▾");
  toggleBtn.type = "button";
  toggleBtn.setAttribute("data-oo-switcher-toggle", "1");
  bar.appendChild(toggleBtn);
  if (switcherMode === "directory" && typeof onToggleBindings === "function") {
    const bindBtn = el("button", "oo-btn oo-switcher-bindings-btn", state._bindingsOpen ? "收起绑定" : "\uD83D\uDD17 槽位绑定");
    bindBtn.type = "button";
    bindBtn.setAttribute("data-oo-bindings-toggle", "1");
    bindBtn.addEventListener("click", () => onToggleBindings());
    bar.appendChild(bindBtn);
  }
  if (switcherMode === "directory" && typeof onToggleSociety === "function") {
    const socBtn = el("button", "oo-btn oo-switcher-society-btn", state._societyOpen ? "返回岗位" : "\uD83C\uDF10 虚拟社会");
    socBtn.type = "button";
    socBtn.setAttribute("data-oo-society-toggle", "1");
    socBtn.addEventListener("click", () => onToggleSociety());
    bar.appendChild(socBtn);
  }
  host.appendChild(bar);
  const popover = el("div", "oo-switcher-popover");
  popover.setAttribute("data-oo-switcher-popover", "1");
  popover.style.display = state._switcherOpen ? "" : "none";
  host.appendChild(popover);
  if (!state._switcherUi) {
    state._switcherUi = {
      query: "",
      selectedOnto: activeOnto,
      selectedWorldId: activeWorldId,
      expandedGroups: new Map,
      otherOpen: false,
      activeRowIdx: -1,
      lastActiveSessionId: state.activeSessionId || ""
    };
  }
  const ui = state._switcherUi;
  if (!state._switcherOpen || ui.lastActiveSessionId !== (state.activeSessionId || "") || !ui.selectedOnto || !sessions.some((s) => (s.ontology || "") === ui.selectedOnto)) {
    ui.selectedOnto = activeOnto;
    ui.selectedWorldId = activeWorldId;
    if (ui.lastActiveSessionId !== (state.activeSessionId || "")) {
      ui.query = "";
      ui.activeRowIdx = -1;
      ui.lastActiveSessionId = state.activeSessionId || "";
    }
  }
  let bodyHost = null;
  let currentRowButtons = [];
  let isComposing = false;
  const paintBodyOnly = ({ curOnto, sbMap, ontoSessions, selWorld, worldSessions }) => {
    if (!bodyHost)
      return;
    clearNode(bodyHost);
    currentRowButtons = [];
    const q = (ui.query || "").trim();
    const sessionByKey = new Map;
    const sessionKey = (obj) => `${obj.surface || "role"}|${obj.role || ""}|${obj.actor_id || ""}|${canonicalRlsKey(obj.rls_tags)}`;
    for (const s of worldSessions) {
      sessionByKey.set(sessionKey(s), s);
    }
    const triggerSelect = (entry) => {
      state._switcherOpen = false;
      ui.query = "";
      ui.activeRowIdx = -1;
      popover.style.display = "none";
      toggleBtn.textContent = "切换身份 ▾";
      const match = entry.session_id ? sessions.find((s) => s.session_id === entry.session_id) : sessionByKey.get(sessionKey(entry));
      const targetMode = entry.mode || (selWorld ? selWorld.mode : "live");
      const targetWorldId = entry.world_id || (selWorld ? selWorld.world_id : "live");
      recordRecentIdentity(state, {
        ontology: entry.ontology || curOnto,
        world_id: targetWorldId,
        mode: targetMode,
        surface: entry.surface || "role",
        role: entry.role || "",
        actor_id: entry.actor_id || "",
        rls_tags: entry.rls_tags || {}
      });
      if (match) {
        onSwitchSession(match, entry.display_name || entry.role_label || formatActorRole(entry.role));
        return;
      }
      if (typeof onActivateIdentity === "function") {
        onActivateIdentity({
          peer_session_id: entry.peer_session_id || selWorld && selWorld.peerSessionId || state.activeSessionId || undefined,
          runtime_module: entry.runtime_module || selWorld && selWorld.runtimeModule || roster && roster.runtime_module || "",
          db_path: entry.db_path || selWorld && selWorld.dbPath || roster && roster.db_path || "",
          mode: targetMode,
          world_id: targetWorldId,
          sandbox_peer_session_id: targetMode === "sandbox" ? entry.peer_session_id || (selWorld ? selWorld.peerSessionId : undefined) : undefined,
          surface: entry.surface || "role",
          role: entry.role || "",
          actor_id: entry.actor_id || "",
          display_name: entry.display_name || "",
          role_label: entry.role_label || "",
          rls_tags: entry.rls_tags || {}
        });
      }
    };
    const makeActorRow = (entry, { showRoleSubtitle = false } = {}) => {
      const matched = entry.session_id ? sessions.find((s) => s.session_id === entry.session_id) : sessionByKey.get(sessionKey(entry));
      const isCur = Boolean(matched && matched.session_id === state.activeSessionId);
      const btn = el("button", "oo-switcher-row" + (isCur ? " oo-switcher-row-active" : ""), "");
      btn.type = "button";
      btn.setAttribute("data-oo-switcher-item", entry.actor_id || entry.role || "");
      const left = el("span", "oo-switcher-row-main", "");
      const pfx = entry.surface === "mailbox" ? "\uD83D\uDCEC " : entry.surface === "public" ? "\uD83C\uDF10 " : entry.actor_type === "agent" ? "\uD83E\uDD16 " : "• ";
      const nameText = entry.display_name || entry.role_label || formatActorRole(entry.role);
      const roleSub = showRoleSubtitle && entry.role_label && entry.role_label !== nameText ? ` · ${entry.role_label}` : "";
      left.textContent = `${pfx}${nameText}${roleSub}`;
      btn.appendChild(left);
      const right = el("span", "oo-switcher-row-meta", "");
      if (entry.is_federated || entry.external_identity && String(entry.external_identity).startsWith("world://")) {
        right.appendChild(el("span", "oo-pill oo-pill-info", "\uD83C\uDF10 联邦"));
      }
      if (entry.actor_type === "agent") {
        right.appendChild(el("span", "oo-pill", "数字员工"));
      }
      if (Number(entry.personal_pending || 0) > 0) {
        right.appendChild(el("span", "oo-pill oo-pill-warn", `${entry.personal_pending} 待办`));
      }
      if (isCur)
        right.appendChild(el("span", "oo-switcher-cur-dot", "● 当前"));
      else if (!matched && switcherMode === "directory")
        right.appendChild(el("span", "oo-switcher-lazy", "点击上岗"));
      btn.appendChild(right);
      btn.addEventListener("click", () => triggerSelect(entry));
      currentRowButtons.push(btn);
      return btn;
    };
    const bodyBox = el("div", "oo-switcher-body");
    const activeExt = (active && active.external_identity ? String(active.external_identity) : "") || (state.currentCard && state.currentCard.actor && state.currentCard.actor.external_identity ? String(state.currentCard.actor.external_identity) : "");
    const linkedFromState = Array.isArray(state.linkedIdentities) ? state.linkedIdentities : [];
    const linkedDerived = activeExt ? sessions.filter((s) => s.session_id !== state.activeSessionId && String(s.external_identity || "") === activeExt) : [];
    const linkedMap = new Map;
    if (activeExt) {
      for (const ls of [...linkedFromState, ...linkedDerived]) {
        if (!ls || String(ls.external_identity || "") !== activeExt)
          continue;
        if (ls.session_id && ls.session_id === state.activeSessionId)
          continue;
        const lkey = ls.session_id || `lazy|${ls.ontology || ""}|${ls.role || ""}|${ls.actor_id || ""}`;
        if (!linkedMap.has(lkey) || ls.session_id && !linkedMap.get(lkey).session_id) {
          linkedMap.set(lkey, ls);
        }
      }
    }
    const linkedList = Array.from(linkedMap.values()).filter((s) => matchesQuery(s, q));
    if (linkedList.length > 0) {
      const lSec = el("div", "oo-switcher-sec oo-switcher-linked");
      lSec.appendChild(el("div", "oo-switcher-sec-title", "\uD83D\uDD17 关联世界身份（跨世界直达）"));
      for (const ls of linkedList) {
        const ontoTxt = ls.ontology_label || ls.ontology || "";
        const rLbl = ls.role_label || formatActorRole(ls.role);
        lSec.appendChild(makeActorRow({
          ...ls,
          display_name: `${ontoTxt} · ${rLbl}`,
          role_label: ls.display_name || rLbl
        }, { showRoleSubtitle: false }));
      }
      bodyBox.appendChild(lSec);
    }
    if (switcherMode === "production") {
      const filtered = worldSessions.filter((s) => matchesQuery(s, q));
      if (filtered.length === 0) {
        bodyBox.appendChild(el("div", "oo-kv", "当前筛选下无可用岗位"));
      } else {
        bodyBox.appendChild(el("div", "oo-switcher-sec-title", "我的可用岗位"));
        for (const s of filtered) {
          bodyBox.appendChild(makeActorRow({
            ...s,
            role_label: s.role_label || formatActorRole(s.role)
          }, { showRoleSubtitle: true }));
        }
      }
      bodyHost.appendChild(bodyBox);
      return;
    }
    const useRoster = Boolean(roster && roster.ontology === curOnto && selWorld && (roster.world_id ? roster.world_id === selWorld.world_id : roster.mode === selWorld.mode));
    const namedAll = [];
    const defaultEntries = [];
    const renderGroupSection = (secTitle, groups) => {
      if (!Array.isArray(groups) || groups.length === 0)
        return;
      const secWrap = el("div", "oo-switcher-sec");
      secWrap.appendChild(el("div", "oo-switcher-sec-title", secTitle));
      let renderedAny = false;
      for (const grp of groups) {
        const allActors = Array.isArray(grp.actors) ? grp.actors : [];
        const hasNamedActors = allActors.length > 0;
        const effectiveActors = hasNamedActors ? allActors : grp.default_actor ? [grp.default_actor] : [];
        for (const a of allActors)
          namedAll.push({ ...a, ontology: curOnto, world_id: selWorld ? selWorld.world_id : "live", mode: selWorld ? selWorld.mode : "live" });
        if (hasNamedActors && grp.default_actor) {
          defaultEntries.push({ ...grp.default_actor, ontology: curOnto, world_id: selWorld ? selWorld.world_id : "live", mode: selWorld ? selWorld.mode : "live" });
        }
        const matchedActors = effectiveActors.filter((a) => matchesQuery(a, q));
        const grpMatchesSelf = q && matchesQuery({ role: grp.role, role_label: grp.role_label }, q);
        const actorsToShow = grpMatchesSelf && matchedActors.length === 0 ? effectiveActors : matchedActors;
        if (q && actorsToShow.length === 0)
          continue;
        if (effectiveActors.length === 0)
          continue;
        renderedAny = true;
        const gKey = `${curOnto}|${grp.surface}|${grp.role}`;
        const hasCurInside = actorsToShow.some((a) => {
          const m = sessionByKey.get(sessionKey(a));
          return m && m.session_id === state.activeSessionId;
        });
        const defaultExpanded = Boolean(q) || hasCurInside || effectiveActors.length <= AUTO_COLLAPSE_THRESHOLD;
        const isExpanded = ui.expandedGroups.has(gKey) ? Boolean(ui.expandedGroups.get(gKey)) : defaultExpanded;
        const gBox = el("div", "oo-switcher-group");
        const pendingParts = [];
        if (Number(grp.pool_pending || 0) > 0)
          pendingParts.push(`池内 ${grp.pool_pending} 待领`);
        else if (Number(grp.total_pending || 0) > 0)
          pendingParts.push(`${grp.total_pending} 在办`);
        const countText = hasNamedActors ? `${allActors.length} 人` : "通用岗位";
        const gMeta = `${countText}${pendingParts.length ? ` · ${pendingParts.join(" · ")}` : ""}`;
        const gBtn = el("button", "oo-switcher-group-head", `${isExpanded ? "▾" : "▸"} ${grp.role_label}（${gMeta}）`);
        gBtn.type = "button";
        gBtn.setAttribute("data-oo-switcher-group", grp.role);
        gBtn.addEventListener("click", () => {
          ui.expandedGroups.set(gKey, !isExpanded);
          paintBodyOnly({ curOnto, sbMap, ontoSessions, selWorld, worldSessions });
        });
        gBox.appendChild(gBtn);
        if (isExpanded) {
          const listEl = el("div", "oo-switcher-group-list");
          for (const a of actorsToShow) {
            listEl.appendChild(makeActorRow({
              ...a,
              ontology: curOnto,
              world_id: selWorld ? selWorld.world_id : "live",
              mode: selWorld ? selWorld.mode : "live"
            }));
          }
          gBox.appendChild(listEl);
        }
        secWrap.appendChild(gBox);
      }
      if (renderedAny)
        bodyBox.appendChild(secWrap);
    };
    let internalGroups = [];
    let externalGroups = [];
    let publicGroups = [];
    if (useRoster) {
      internalGroups = roster.internal_roles || [];
      externalGroups = roster.external_organs || [];
      publicGroups = Array.isArray(roster.public_portals) ? roster.public_portals : [];
    } else {
      const byRole = new Map;
      for (const s of worldSessions) {
        if (s.surface === "public") {
          publicGroups.push({
            role: s.role || "__public__",
            role_label: s.role_label || "公开服务台",
            surface: "public",
            pool_pending: 0,
            total_pending: 0,
            actors: [{ ...s, role_label: s.role_label || "公开服务台", personal_pending: 0 }]
          });
          continue;
        }
        if (isSyntheticDefaultActor(s)) {
          defaultEntries.push({ ...s, role_label: s.role_label || formatActorRole(s.role), is_default: true });
          continue;
        }
        const k = `${s.surface || "role"}|${s.role || ""}`;
        if (!byRole.has(k)) {
          byRole.set(k, {
            role: s.role || "",
            role_label: s.role_label || formatActorRole(s.role),
            surface: s.surface || "role",
            pool_pending: 0,
            total_pending: 0,
            actors: []
          });
        }
        byRole.get(k).actors.push({
          ...s,
          role_label: s.role_label || formatActorRole(s.role),
          personal_pending: 0
        });
      }
      for (const g of byRole.values()) {
        if (g.surface === "mailbox")
          externalGroups.push(g);
        else
          internalGroups.push(g);
      }
    }
    const allNamedPool = [];
    for (const g of [...internalGroups, ...externalGroups]) {
      for (const a of g.actors || []) {
        allNamedPool.push({ ...a, ontology: curOnto, world_id: selWorld ? selWorld.world_id : "live", mode: selWorld ? selWorld.mode : "live" });
      }
    }
    if (!q) {
      const recentKeys = loadRecentKeys(state);
      const recentEntries = [];
      for (const rk of recentKeys) {
        const hit = allNamedPool.find((a) => identityKey(a) === rk);
        if (hit)
          recentEntries.push(hit);
        if (recentEntries.length >= MAX_RECENT)
          break;
      }
      if (recentEntries.length > 0) {
        const rSec = el("div", "oo-switcher-sec");
        rSec.appendChild(el("div", "oo-switcher-sec-title", "★ 最近常用"));
        for (const r of recentEntries)
          rSec.appendChild(makeActorRow(r, { showRoleSubtitle: true }));
        bodyBox.appendChild(rSec);
      }
    }
    if (!useRoster && state._switcherLoading) {
      bodyBox.appendChild(el("div", "oo-kv", "正在加载全部岗位与人员名录…"));
    } else if (!useRoster && state._switcherError) {
      const errNotice = el("div", "oo-kv oo-switcher-notice", state._switcherError);
      errNotice.setAttribute("data-oo-switcher-error", "1");
      bodyBox.appendChild(errNotice);
    }
    renderGroupSection("内部岗位", internalGroups);
    renderGroupSection("对外公开窗口", publicGroups);
    renderGroupSection("外部终端", externalGroups);
    if (switcherMode === "directory" && state._allowAdminSwitch && state._adminIdentity) {
      const admEntry = {
        ...state._adminIdentity,
        ontology: curOnto,
        mode: selWorld ? selWorld.mode : "live",
        world_id: selWorld ? selWorld.world_id : "live",
        peer_session_id: selWorld && selWorld.peerSessionId || state.activeSessionId || ""
      };
      if (matchesQuery(admEntry, q)) {
        const admSec = el("div", "oo-switcher-sec");
        admSec.setAttribute("data-oo-switcher-admin-section", "1");
        admSec.appendChild(el("div", "oo-switcher-sec-title", "\uD83D\uDEE1 系统管理"));
        const admRow = makeActorRow(admEntry, { showRoleSubtitle: false });
        admRow.setAttribute("data-oo-switcher-admin-entry", "1");
        admSec.appendChild(admRow);
        bodyBox.appendChild(admSec);
      }
    }
    const otherDefaults = defaultEntries.filter((d) => matchesQuery(d, q));
    const otherWorldSessions = selWorld ? ontoSessions.filter((s) => (s.world_id || (s.mode === "sandbox" ? `sb_${String(s.session_id || "").slice(-6)}` : "live")) !== selWorld.world_id && matchesQuery(s, q)) : [];
    const totalOther = otherDefaults.length + otherWorldSessions.length;
    if (totalOther > 0) {
      const oWrap = el("div", "oo-switcher-sec oo-switcher-other");
      const openNow = Boolean(q) || Boolean(ui.otherOpen) || allNamedPool.length === 0 && otherDefaults.length > 0;
      const oToggle = el("button", "oo-switcher-group-head", `${openNow ? "▾" : "▸"} 其它（通用默认视角 / 其它沙盘 · ${totalOther}）`);
      oToggle.type = "button";
      oToggle.setAttribute("data-oo-switcher-other", "1");
      oToggle.addEventListener("click", () => {
        ui.otherOpen = !openNow;
        paintBodyOnly({ curOnto, sbMap, ontoSessions, selWorld, worldSessions });
      });
      oWrap.appendChild(oToggle);
      if (openNow) {
        const oList = el("div", "oo-switcher-group-list");
        for (const d of otherDefaults)
          oList.appendChild(makeActorRow(d, { showRoleSubtitle: false }));
        for (const os of otherWorldSessions) {
          const wLbl = worldDisplayLabel(os.world_id || "", os.mode, sbMap, os.instance_label || os.instance_id || "");
          oList.appendChild(makeActorRow({
            ...os,
            display_name: `${os.display_name || os.role_label || formatActorRole(os.role)}（${wLbl}）`,
            role_label: os.role_label || formatActorRole(os.role)
          }, { showRoleSubtitle: false }));
        }
        oWrap.appendChild(oList);
      }
      bodyBox.appendChild(oWrap);
    }
    if (currentRowButtons.length === 0) {
      bodyBox.appendChild(el("div", "oo-kv", q ? `未找到匹配「${q}」的人员或岗位` : "当前业务暂无可切换身份"));
    }
    bodyHost.appendChild(bodyBox);
  };
  const paintPopover = () => {
    clearNode(popover);
    const curOnto = ui.selectedOnto || activeOnto;
    const sbMap = buildSandboxMap(curOnto);
    const ontoSessions = sessions.filter((s) => (s.ontology || "") === curOnto);
    const ontoMap = new Map;
    for (const s of sessions) {
      const o = s.ontology || "";
      if (o && !ontoMap.has(o))
        ontoMap.set(o, s.ontology_label || o);
    }
    const worldEntries = [];
    const worldEntryMap = new Map;
    for (const s of ontoSessions) {
      const wid = s.world_id || (s.mode === "sandbox" ? `sb_${String(s.session_id || "").slice(-6)}` : "live");
      const isPub = String(s.surface || "") === "public";
      if (!worldEntryMap.has(wid)) {
        const entry = {
          world_id: wid,
          mode: s.mode === "sandbox" ? "sandbox" : "live",
          label: worldDisplayLabel(wid, s.mode, sbMap, s.instance_label || s.instance_id || ""),
          peerSessionId: isPub ? "" : s.session_id,
          runtimeModule: s.runtime_module || "",
          dbPath: s.db_path || ""
        };
        worldEntryMap.set(wid, entry);
        worldEntries.push(entry);
      } else {
        const entry = worldEntryMap.get(wid);
        if (!entry.peerSessionId && !isPub) {
          entry.peerSessionId = s.session_id;
          if (!entry.runtimeModule && s.runtime_module)
            entry.runtimeModule = s.runtime_module;
          if (!entry.dbPath && s.db_path)
            entry.dbPath = s.db_path;
        }
      }
    }
    const seenWorlds = new Set(worldEntryMap.keys());
    if (worldEntries.length > 0 && !seenWorlds.has(ui.selectedWorldId)) {
      ui.selectedWorldId = seenWorlds.has(activeWorldId) ? activeWorldId : worldEntries[0].world_id;
    }
    const selWorld = worldEntries.find((w) => w.world_id === ui.selectedWorldId) || worldEntries[0] || null;
    const worldSessions = selWorld ? ontoSessions.filter((s) => (s.world_id || (s.mode === "sandbox" ? `sb_${String(s.session_id || "").slice(-6)}` : "live")) === selWorld.world_id) : ontoSessions;
    const topBox = el("div", "oo-switcher-top");
    const showSearch = switcherMode === "directory" || sessions.length > 5;
    let searchInput = null;
    if (showSearch) {
      searchInput = el("input", "oo-input oo-switcher-search");
      searchInput.type = "text";
      searchInput.placeholder = "\uD83D\uDD0D 搜索姓名 / 岗位 / 编号…";
      searchInput.value = ui.query || "";
      searchInput.setAttribute("data-oo-switcher-search", "1");
      topBox.appendChild(searchInput);
    }
    const scopeRow = el("div", "oo-switcher-scope");
    if (ontoMap.size > 1) {
      const ontoSel = el("select", "oo-input oo-switcher-select");
      ontoSel.setAttribute("data-oo-switcher-ontology", "1");
      for (const [oKey, oLbl] of ontoMap.entries()) {
        const opt = el("option", "", `业务：${oLbl}`);
        opt.value = oKey;
        if (oKey === curOnto)
          opt.selected = true;
        ontoSel.appendChild(opt);
      }
      ontoSel.addEventListener("change", () => {
        ui.selectedOnto = ontoSel.value;
        ui.selectedWorldId = "";
        paintPopover();
        if (switcherMode === "directory" && typeof onLoadDirectory === "function") {
          const nextPeer = sessions.find((s) => (s.ontology || "") === ui.selectedOnto && (!s.surface || s.surface === "role")) || sessions.find((s) => (s.ontology || "") === ui.selectedOnto);
          if (nextPeer) {
            const nextWid = nextPeer.world_id || (nextPeer.mode === "sandbox" ? `sb_${String(nextPeer.session_id || "").slice(-6)}` : "live");
            onLoadDirectory(nextWid, nextPeer.session_id);
          }
        }
      });
      scopeRow.appendChild(ontoSel);
    } else if (curOnto) {
      scopeRow.appendChild(el("span", "oo-badge", `业务：${ontoMap.get(curOnto) || curOnto}`));
    }
    if (worldEntries.length > 1) {
      const wSel = el("select", "oo-input oo-switcher-select");
      wSel.setAttribute("data-oo-switcher-world", "1");
      for (const w of worldEntries) {
        const opt = el("option", "", `环境：${w.label}`);
        opt.value = w.world_id;
        if (selWorld && w.world_id === selWorld.world_id)
          opt.selected = true;
        wSel.appendChild(opt);
      }
      wSel.addEventListener("change", () => {
        ui.selectedWorldId = wSel.value;
        paintPopover();
        if (switcherMode === "directory" && typeof onLoadDirectory === "function") {
          const nextW = worldEntries.find((w) => w.world_id === wSel.value);
          onLoadDirectory(wSel.value, nextW ? nextW.peerSessionId : undefined);
        }
      });
      scopeRow.appendChild(wSel);
    } else if (selWorld) {
      scopeRow.appendChild(el("span", selWorld.mode === "sandbox" ? "oo-badge oo-badge-sandbox" : "oo-badge oo-badge-live", selWorld.label));
    }
    topBox.appendChild(scopeRow);
    popover.appendChild(topBox);
    bodyHost = el("div", "oo-switcher-body-host");
    popover.appendChild(bodyHost);
    const ctx = { curOnto, sbMap, ontoSessions, selWorld, worldSessions };
    paintBodyOnly(ctx);
    if (searchInput) {
      searchInput.addEventListener("compositionstart", () => {
        isComposing = true;
      });
      searchInput.addEventListener("compositionend", () => {
        isComposing = false;
        ui.query = searchInput.value;
        ui.activeRowIdx = -1;
        paintBodyOnly(ctx);
      });
      searchInput.addEventListener("input", () => {
        if (isComposing)
          return;
        ui.query = searchInput.value;
        ui.activeRowIdx = -1;
        paintBodyOnly(ctx);
      });
      searchInput.addEventListener("keydown", (ev) => {
        if (ev.key === "Escape") {
          state._switcherOpen = false;
          popover.style.display = "none";
          toggleBtn.textContent = "切换身份 ▾";
        } else if (ev.key === "ArrowDown" && currentRowButtons.length > 0) {
          ui.activeRowIdx = (ui.activeRowIdx + 1) % currentRowButtons.length;
          if (typeof currentRowButtons[ui.activeRowIdx].focus === "function")
            currentRowButtons[ui.activeRowIdx].focus();
        } else if (ev.key === "ArrowUp" && currentRowButtons.length > 0) {
          ui.activeRowIdx = (ui.activeRowIdx - 1 + currentRowButtons.length) % currentRowButtons.length;
          if (typeof currentRowButtons[ui.activeRowIdx].focus === "function")
            currentRowButtons[ui.activeRowIdx].focus();
        } else if (ev.key === "Enter" && currentRowButtons.length > 0) {
          const target = currentRowButtons[ui.activeRowIdx >= 0 ? ui.activeRowIdx : 0];
          if (target)
            target.click();
        }
      });
    }
  };
  toggleBtn.addEventListener("click", () => {
    state._switcherOpen = !state._switcherOpen;
    popover.style.display = state._switcherOpen ? "" : "none";
    toggleBtn.textContent = state._switcherOpen ? "切换身份 ▴" : "切换身份 ▾";
    if (state._switcherOpen) {
      ui.selectedOnto = activeOnto;
      ui.selectedWorldId = activeWorldId;
      ui.query = "";
      ui.activeRowIdx = -1;
      paintPopover();
      if (switcherMode === "directory" && typeof onLoadDirectory === "function") {
        const dirRolePeer = active && (!active.surface || active.surface === "role") && active || sessions.find((s) => (!s.surface || s.surface === "role") && (s.ontology || "") === activeOnto && (s.world_id || (s.mode === "sandbox" ? `sb_${String(s.session_id || "").slice(-6)}` : "live")) === activeWorldId) || sessions.find((s) => (!s.surface || s.surface === "role") && (s.ontology || "") === activeOnto) || sessions.find((s) => !s.surface || s.surface === "role") || active;
        onLoadDirectory(activeWorldId, dirRolePeer ? dirRolePeer.session_id : undefined);
      }
    }
  });
  if (state._switcherOpen) {
    paintPopover();
  }
  return host;
}
function createSwitcherCallbacks({ state, bridge, extractToolPayload, invokeServerTool, render }) {
  return {
    onSwitchSession: (s, whoText) => {
      if (s.session_id !== state.activeSessionId)
        state.history = [];
      state._societyOpen = false;
      state.activeSessionId = s.session_id;
      const toolName = s.surface === "mailbox" ? "work_items" : "get_role_handbook";
      const toolArgs = s.surface === "mailbox" ? { session_id: s.session_id, op: "inbox", ui_initiated: true } : { session_id: s.session_id, ui_initiated: true };
      invokeServerTool(toolName, toolArgs, `正在切换到「${whoText}」...`);
    },
    onActivateIdentity: async (spec) => {
      const args = {
        role: spec.role,
        surface: spec.surface || "role",
        actor_id: spec.actor_id,
        mode: spec.mode || "live",
        emit_cards: true,
        ui_initiated: true
      };
      if (spec.display_name)
        args.actor_display_name = spec.display_name;
      if (spec.runtime_module)
        args.runtime_module = spec.runtime_module;
      else if (spec.peer_session_id)
        args.peer_session_id = spec.peer_session_id;
      if (spec.db_path)
        args.db_path = spec.db_path;
      if (spec.sandbox_peer_session_id)
        args.sandbox_peer_session_id = spec.sandbox_peer_session_id;
      if (spec.rls_tags && Object.keys(spec.rls_tags).length > 0)
        args.rls_tags = spec.rls_tags;
      await invokeServerTool("open_session", args, `正在上岗「${spec.display_name || spec.role_label || spec.role}」...`);
      if (bridge && typeof bridge.callServerTool === "function") {
        try {
          const lres = extractToolPayload(await bridge.callServerTool({ name: "list_active_sessions", arguments: {} }));
          if (lres.sessions)
            state.sessions = lres.sessions;
          if (lres.data && lres.data.switcher_mode)
            state.switcherMode = lres.data.switcher_mode;
          render();
        } catch {}
      }
    },
    onLoadDirectory: async (targetWorldId, targetSessionId) => {
      const allSess = Array.isArray(state.sessions) ? state.sessions : [];
      const rawSid = targetSessionId || state.activeSessionId;
      const rawObj = allSess.find((s) => s.session_id === rawSid) || null;
      let sid = rawSid;
      if (rawObj && rawObj.surface && rawObj.surface !== "role") {
        const rawOnto = rawObj.ontology || "";
        const rawWid = targetWorldId || rawObj.world_id || (rawObj.mode === "sandbox" ? `sb_${String(rawObj.session_id || "").slice(-6)}` : "live");
        const rolePeer = allSess.find((s) => (!s.surface || s.surface === "role") && (s.ontology || "") === rawOnto && (s.world_id || (s.mode === "sandbox" ? `sb_${String(s.session_id || "").slice(-6)}` : "live")) === rawWid) || allSess.find((s) => (!s.surface || s.surface === "role") && (s.ontology || "") === rawOnto) || allSess.find((s) => !s.surface || s.surface === "role");
        if (rolePeer)
          sid = rolePeer.session_id;
      }
      if (!sid || !bridge || typeof bridge.callServerTool !== "function")
        return;
      state._switcherLoading = true;
      state._switcherError = "";
      try {
        const dirArgs = { session_id: sid, op: "identity_directory", ui_initiated: true };
        if (targetWorldId)
          dirArgs.world_id = targetWorldId;
        const dres = extractToolPayload(await bridge.callServerTool({ name: "world_ops", arguments: dirArgs }));
        state._switcherLoading = false;
        if (dres.error) {
          state._switcherError = "当前仅显示已打开会话；未能拉取完整岗位与人员名录，请重启或重连工作台服务后重试。";
        } else {
          const d = dres.data || {};
          if (Array.isArray(d.sessions) && (!targetSessionId || targetSessionId === state.activeSessionId || sid === state.activeSessionId)) {
            state.sessions = d.sessions;
          }
          if (d.switcher_mode)
            state.switcherMode = d.switcher_mode;
          if (d.roster !== undefined)
            state.identityRoster = d.roster;
          if (Array.isArray(d.linked_identities))
            state.linkedIdentities = d.linked_identities;
          state._allowAdminSwitch = Boolean(d.allow_admin_switch && d.switcher_mode !== "production");
          state._adminIdentity = state._allowAdminSwitch && d.admin_identity ? d.admin_identity : null;
          state._switcherError = "";
        }
        if (state._switcherOpen)
          render();
      } catch {
        state._switcherLoading = false;
        state._switcherError = "当前仅显示已打开会话；未能拉取完整岗位与人员名录，请重启或重连工作台服务后重试。";
        if (state._switcherOpen)
          render();
      }
    }
  };
}

// ../antigravity-openontology/ui/src/bindings_panel.js
var SLOT_KIND_LABELS = {
  role: "对内进驻 · 内部岗位",
  organ: "对内进驻 · 内部协同终端",
  service: "对下依赖 · 外部服务接口",
  agent: "对下依赖 · 外部黑盒协作者",
  event: "对下依赖 · 外部事件订阅"
};
var SLOT_ORDER = ["role", "organ", "service", "agent", "event"];
var BOUND_KIND_BADGES = {
  ontology: { icon: "\uD83C\uDF10", label: "本体世界" },
  pooled_ontology: { icon: "\uD83C\uDF10", label: "联邦主体" },
  agent: { icon: "\uD83E\uDD16", label: "数字员工" },
  human: { icon: "\uD83D\uDC64", label: "本地人工账号" },
  object: { icon: "⚙", label: "服务对象" },
  remote: { icon: "\uD83D\uDD17", label: "外部系统" }
};
var STATUS_LABELS = {
  active: { text: "生效中", cls: "oo-pill oo-pill-ok" },
  pending: { text: "待确认", cls: "oo-pill oo-pill-warn" },
  suspended: { text: "已暂停", cls: "oo-pill oo-pill-warn" },
  revoked: { text: "已解除", cls: "oo-pill oo-pill-err" }
};
function parseRlsTagsInput(raw) {
  const txt = String(raw || "").trim();
  if (!txt)
    return { ok: true, tags: {} };
  const tags = {};
  const parts = txt.split(/[,，]/).map((s) => s.trim()).filter(Boolean);
  for (const part of parts) {
    const eq = part.indexOf("=");
    if (eq <= 0 || eq >= part.length - 1) {
      return { ok: false, error: `数据范围标签格式无效：「${part}」，请使用 键=值 格式（如 perspective=ux）` };
    }
    const k = part.slice(0, eq).trim();
    const v = part.slice(eq + 1).trim();
    if (!k || !v) {
      return { ok: false, error: `数据范围标签键值不能为空：「${part}」` };
    }
    tags[k] = v;
  }
  return { ok: true, tags };
}
function copyTextSafe(text, doc) {
  const val = String(text || "");
  if (!val)
    return Promise.resolve(false);
  if (typeof navigator !== "undefined" && navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
    return navigator.clipboard.writeText(val).then(() => true).catch(() => false);
  }
  try {
    const targetDoc = doc || (typeof document !== "undefined" ? document : null);
    if (targetDoc && typeof targetDoc.createElement === "function" && targetDoc.body) {
      const ta = targetDoc.createElement("textarea");
      ta.value = val;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      targetDoc.body.appendChild(ta);
      if (typeof ta.select === "function")
        ta.select();
      const ok = typeof targetDoc.execCommand === "function" ? Boolean(targetDoc.execCommand("copy")) : false;
      ta.remove();
      return Promise.resolve(ok);
    }
  } catch (_) {}
  return Promise.resolve(false);
}
function createBindingsCallbacks({ state, bridge, extractToolPayload, invokeServerTool, render }) {
  const loadBindings = async (opts = {}) => {
    if (!state.activeSessionId || !bridge || typeof bridge.callServerTool !== "function")
      return;
    if (!opts || !opts.preserveIssuedLease) {
      state._issuedAgentLease = null;
    }
    state._bindingsLoading = true;
    state._bindingsError = "";
    render();
    try {
      const res = extractToolPayload(await bridge.callServerTool({
        name: "world_ops",
        arguments: { session_id: state.activeSessionId, op: "list_bindings", include_disabled: true, ui_initiated: true }
      }));
      state._bindingsLoading = false;
      if (res.error)
        state._bindingsError = res.error.message || "无法读取绑定清单";
      else
        state._bindingsData = res.data || { bindings: [] };
    } catch (err) {
      state._bindingsLoading = false;
      state._bindingsError = err && err.message || "无法读取绑定清单";
    }
    render();
  };
  const mutateBinding = async (opName, b) => {
    if (!state.activeSessionId || !bridge || typeof bridge.callServerTool !== "function")
      return;
    const res = extractToolPayload(await bridge.callServerTool({
      name: "world_ops",
      arguments: { session_id: state.activeSessionId, op: opName, binding_id: b.binding_id, ui_initiated: true }
    }));
    if (res.error) {
      state._bindingsError = res.error.message || "绑定操作未通过";
      render();
      return;
    }
    state.writeGeneration = (state.writeGeneration || 0) + 1;
    state._bindingsDirty = true;
    await loadBindings();
  };
  const bindExternalAgent = async (payload) => {
    if (!state.activeSessionId || !bridge || typeof bridge.callServerTool !== "function")
      return;
    state._bindAgentSubmitting = true;
    state._bindAgentError = "";
    render();
    try {
      const args = {
        session_id: state.activeSessionId,
        op: "bind_external_agent_lease",
        role_name: payload.role_name,
        display_name: payload.display_name,
        ttl_seconds: payload.ttl_seconds,
        ui_initiated: true
      };
      if (payload.rls_tags && Object.keys(payload.rls_tags).length > 0)
        args.rls_tags = payload.rls_tags;
      if (payload.a2a_endpoint)
        args.a2a_endpoint = payload.a2a_endpoint;
      if (payload.bound_world_uri)
        args.bound_world_uri = payload.bound_world_uri;
      const res = extractToolPayload(await bridge.callServerTool({
        name: "world_ops",
        arguments: args
      }));
      state._bindAgentSubmitting = false;
      if (res.error) {
        state._bindAgentError = res.error.message || "外部智能体绑定与租约签发未通过";
        render();
        return;
      }
      state._issuedAgentLease = res.data || null;
      state._bindAgentFormOpen = false;
      state._bindAgentError = "";
      state._bindAgentDraft = null;
      state.writeGeneration = (state.writeGeneration || 0) + 1;
      state._bindingsDirty = true;
      await loadBindings({ preserveIssuedLease: true });
    } catch (err) {
      state._bindAgentSubmitting = false;
      state._bindAgentError = err && err.message || "外部智能体绑定与租约签发失败";
      render();
    }
  };
  const toggleBindAgentForm = () => {
    state._bindAgentFormOpen = !state._bindAgentFormOpen;
    state._bindAgentError = "";
    render();
  };
  const dismissIssuedLease = () => {
    state._issuedAgentLease = null;
    render();
  };
  const switchToAdmin = async () => {
    if (!state.activeSessionId || !bridge || typeof bridge.callServerTool !== "function")
      return;
    const prevSid = state.activeSessionId;
    const sessions = Array.isArray(state.sessions) ? state.sessions : [];
    const active = sessions.find((s) => s.session_id === prevSid) || sessions[0] || null;
    const targetMode = active && active.mode === "sandbox" ? "sandbox" : "live";
    const openArgs = {
      role: "admin",
      surface: "role",
      actor_id: "admin:workbench",
      actor_display_name: "系统管理员（槽位与租约管理）",
      peer_session_id: prevSid,
      mode: targetMode,
      emit_cards: true,
      ui_initiated: true
    };
    if (targetMode === "sandbox")
      openArgs.sandbox_peer_session_id = prevSid;
    await invokeServerTool("open_session", openArgs, "正在切换至「系统管理员（槽位与租约管理）」...");
    try {
      const lres = extractToolPayload(await bridge.callServerTool({ name: "list_active_sessions", arguments: {} }));
      if (lres.sessions)
        state.sessions = lres.sessions;
      if (lres.data && lres.data.switcher_mode)
        state.switcherMode = lres.data.switcher_mode;
    } catch (_) {}
    if (state.activeSessionId && state.activeSessionId !== prevSid) {
      state._bindingsOpen = true;
      await loadBindings();
    }
  };
  const closeBindings = () => {
    state._bindingsOpen = false;
    state._issuedAgentLease = null;
    state._bindAgentFormOpen = false;
    state._bindAgentError = "";
    state._bindAgentDraft = null;
    if (state._bindingsDirty && state.activeSessionId && state.currentCard && state.currentCard.card_type === "role") {
      state._bindingsDirty = false;
      return invokeServerTool("get_role_handbook", { session_id: state.activeSessionId }, "正在刷新岗位工作台...", { replaceTop: true });
    }
    render();
  };
  return {
    loadBindings,
    mutateBinding,
    bindExternalAgent,
    toggleBindAgentForm,
    dismissIssuedLease,
    switchToAdmin,
    closeBindings
  };
}
function renderIssuedLeaseCard(el, lease, { onDismiss }) {
  const card = el("div", "oo-issued-lease-card");
  card.setAttribute("data-oo-issued-lease-card", "1");
  const top = el("div", "oo-issued-lease-head");
  top.appendChild(el("strong", "", "\uD83D\uDD11 短期岗位租约已签发（明文令牌仅此显示一次）"));
  const closeBtn = el("button", "oo-btn", "我已保存，关闭");
  closeBtn.type = "button";
  closeBtn.setAttribute("data-oo-dismiss-issued-lease", "1");
  closeBtn.addEventListener("click", () => onDismiss && onDismiss());
  top.appendChild(closeBtn);
  card.appendChild(top);
  const tokRow = el("div", "oo-lease-token-row");
  const tokCode = el("code", "oo-lease-token", lease.access_token || "");
  tokCode.setAttribute("data-oo-issued-token", "1");
  tokRow.appendChild(tokCode);
  const copyBtn = el("button", "oo-btn oo-btn-primary", "\uD83D\uDCCB 复制令牌");
  copyBtn.type = "button";
  copyBtn.setAttribute("data-oo-copy-issued-token", "1");
  copyBtn.addEventListener("click", () => {
    copyTextSafe(lease.access_token || "", copyBtn.ownerDocument).then(() => {
      copyBtn.textContent = "✓ 已复制";
    });
  });
  tokRow.appendChild(copyBtn);
  card.appendChild(tokRow);
  const metaLines = [
    `绑定编号：${lease.binding_id || ""}`,
    `租约编号：${lease.lease_id || ""}`,
    `进驻岗位：${lease.role_label || lease.role_name || ""}`,
    `到期时间：${lease.expires_at || ""}`
  ];
  if (lease.a2a_endpoint)
    metaLines.push(`A2A 回调：${lease.a2a_endpoint}`);
  if (lease.rls_tags && Object.keys(lease.rls_tags).length > 0) {
    metaLines.push(`数据范围：${Object.entries(lease.rls_tags).map(([k, v]) => `${k}=${v}`).join(" / ")}`);
  }
  card.appendChild(el("div", "oo-kv oo-issued-lease-meta", metaLines.join(" · ")));
  if (lease.osdk_mcp_url || lease.osdk_base_url) {
    const epWrap = el("div", "oo-kv oo-issued-lease-endpoints");
    if (lease.osdk_mcp_url) {
      const line = el("div", "");
      line.appendChild(el("span", "", "OSDK MCP 地址："));
      line.appendChild(el("code", "oo-lease-url", lease.osdk_mcp_url));
      epWrap.appendChild(line);
    }
    if (lease.osdk_base_url) {
      const line = el("div", "");
      line.appendChild(el("span", "", "OSDK REST 基址："));
      line.appendChild(el("code", "oo-lease-url", lease.osdk_base_url));
      epWrap.appendChild(line);
    }
    card.appendChild(epWrap);
  }
  return card;
}
function renderBindAgentForm(el, state, data, { onSubmit, onCancel }) {
  const form = el("form", "oo-bind-agent-form");
  form.setAttribute("data-oo-bind-agent-form", "1");
  const draft = state._bindAgentDraft || {};
  const roles = Array.isArray(data && data.available_roles) ? data.available_roles : [];
  const allowLoopback = Boolean(data && data.allow_loopback_a2a);
  const head = el("div", "oo-bind-agent-form-head");
  head.appendChild(el("strong", "", "绑定外部自治智能体并签发短期岗位租约"));
  head.appendChild(el("span", "oo-kv", allowLoopback ? "当前宿主机已开启本地回环白名单，支持本机桥接地址（如 127.0.0.1）与公网 HTTPS 地址" : "默认启用 SSRF 防护，仅接受合法公网 HTTPS/HTTP 回调地址（本地桥接需在宿主机开启 OO_ALLOW_LOOPBACK_A2A=1）"));
  form.appendChild(head);
  const grid = el("div", "oo-bind-agent-grid");
  const roleField = el("label", "oo-bind-field");
  roleField.appendChild(el("span", "oo-bind-label", "目标内部岗位 *"));
  const roleSel = el("select", "oo-input");
  roleSel.setAttribute("data-oo-bind-field", "role_name");
  roleSel.required = true;
  if (roles.length === 0) {
    const opt = el("option", "", "当前世界暂无可绑定的内部岗位");
    opt.value = "";
    roleSel.appendChild(opt);
  } else {
    for (const r of roles) {
      const lbl = r.label && r.label !== r.name ? `${r.label}（${r.name}）` : r.name;
      const opt = el("option", "", lbl);
      opt.value = r.name;
      if (draft.role_name === r.name)
        opt.selected = true;
      roleSel.appendChild(opt);
    }
  }
  roleField.appendChild(roleSel);
  grid.appendChild(roleField);
  const nameField = el("label", "oo-bind-field");
  nameField.appendChild(el("span", "oo-bind-label", "外部智能体名称 *"));
  const nameInput = el("input", "oo-input");
  nameInput.type = "text";
  nameInput.required = true;
  nameInput.placeholder = "例如：Antigravity 体验评委";
  nameInput.value = draft.display_name || "";
  nameInput.setAttribute("data-oo-bind-field", "display_name");
  nameField.appendChild(nameInput);
  grid.appendChild(nameField);
  const rlsField = el("label", "oo-bind-field");
  rlsField.appendChild(el("span", "oo-bind-label", "数据范围隔离标签（可选）"));
  const rlsInput = el("input", "oo-input");
  rlsInput.type = "text";
  rlsInput.placeholder = "如 perspective=ux（多对请用逗号分隔）";
  rlsInput.value = draft.rls_tags || "";
  rlsInput.setAttribute("data-oo-bind-field", "rls_tags");
  rlsField.appendChild(rlsInput);
  grid.appendChild(rlsField);
  const epField = el("label", "oo-bind-field");
  epField.appendChild(el("span", "oo-bind-label", "A2A 派单回调地址（可选）"));
  const epInput = el("input", "oo-input");
  epInput.type = "text";
  epInput.placeholder = "https://... 或本地桥接 http://127.0.0.1:18890/a2a";
  epInput.value = draft.a2a_endpoint || "";
  epInput.setAttribute("data-oo-bind-field", "a2a_endpoint");
  epField.appendChild(epInput);
  grid.appendChild(epField);
  const ttlField = el("label", "oo-bind-field");
  ttlField.appendChild(el("span", "oo-bind-label", "租约有效期（秒，上限 86400）"));
  const ttlInput = el("input", "oo-input");
  ttlInput.type = "number";
  ttlInput.min = "1";
  ttlInput.max = "86400";
  ttlInput.value = String(draft.ttl_seconds || "3600");
  ttlInput.setAttribute("data-oo-bind-field", "ttl_seconds");
  ttlField.appendChild(ttlInput);
  grid.appendChild(ttlField);
  form.appendChild(grid);
  if (state._bindAgentError) {
    const errBox = el("div", "oo-kv oo-switcher-notice", state._bindAgentError);
    errBox.setAttribute("data-oo-bind-agent-error", "1");
    form.appendChild(errBox);
  }
  const actions = el("div", "oo-actions oo-actions-inline");
  const submitBtn = el("button", "oo-btn oo-btn-primary", state._bindAgentSubmitting ? "正在签发短期租约..." : "签发短期岗位租约并绑定");
  submitBtn.type = "submit";
  submitBtn.disabled = Boolean(state._bindAgentSubmitting) || roles.length === 0;
  submitBtn.setAttribute("data-oo-bind-agent-submit", "1");
  actions.appendChild(submitBtn);
  const cancelBtn = el("button", "oo-btn", "取消");
  cancelBtn.type = "button";
  cancelBtn.addEventListener("click", () => onCancel && onCancel());
  actions.appendChild(cancelBtn);
  form.appendChild(actions);
  form.addEventListener("submit", (ev) => {
    ev.preventDefault();
    const roleVal = String(roleSel.value || "").trim();
    const nameVal = String(nameInput.value || "").trim();
    const rlsRaw = String(rlsInput.value || "").trim();
    const epVal = String(epInput.value || "").trim();
    const ttlRaw = String(ttlInput.value || "3600").trim();
    state._bindAgentDraft = {
      role_name: roleVal,
      display_name: nameVal,
      rls_tags: rlsRaw,
      a2a_endpoint: epVal,
      ttl_seconds: ttlRaw
    };
    if (!roleVal) {
      state._bindAgentError = "请选择目标内部岗位";
      if (onCancel)
        onCancel({ keepOpen: true });
      return;
    }
    if (!nameVal) {
      state._bindAgentError = "请填写外部智能体名称";
      if (onCancel)
        onCancel({ keepOpen: true });
      return;
    }
    const parsedRls = parseRlsTagsInput(rlsRaw);
    if (!parsedRls.ok) {
      state._bindAgentError = parsedRls.error;
      if (onCancel)
        onCancel({ keepOpen: true });
      return;
    }
    const ttlNum = Number(ttlRaw);
    if (!Number.isInteger(ttlNum) || ttlNum < 1 || ttlNum > 86400) {
      state._bindAgentError = "租约有效期须为 1 至 86400 之间的整数秒";
      if (onCancel)
        onCancel({ keepOpen: true });
      return;
    }
    if (onSubmit) {
      onSubmit({
        role_name: roleVal,
        display_name: nameVal,
        rls_tags: parsedRls.tags,
        a2a_endpoint: epVal,
        ttl_seconds: ttlNum
      });
    }
  });
  return form;
}
function renderBindingsPanel(el, state, {
  onRefresh,
  onSuspend,
  onRevoke,
  onAccept,
  onClose,
  onToggleBindAgentForm,
  onBindExternalAgent,
  onDismissIssuedLease,
  onSwitchToAdmin,
  onRender
}) {
  const wrap = el("div", "oo-bindings-drawer");
  wrap.setAttribute("data-oo-bindings-panel", "1");
  const data = state._bindingsData;
  const canManage = data && data.can_manage !== undefined ? Boolean(data.can_manage) : true;
  const canSwitchAdmin = Boolean(!canManage && data && data.can_switch_admin && typeof onSwitchToAdmin === "function");
  const head = el("div", "oo-bindings-head");
  const titleWrap = el("div", "oo-bindings-title-wrap");
  titleWrap.appendChild(el("strong", "", "\uD83D\uDD17 槽位与在岗绑定管理"));
  titleWrap.appendChild(el("span", "oo-kv", canManage ? "查看并管理本世界的对内进驻与对下外部依赖，支持外部智能体租约进驻，解除绑定后权限立即失效" : "当前岗位为只读视角，如需解聘、绑定外部智能体或签发租约，请切换至系统管理员操作"));
  head.appendChild(titleWrap);
  const controls = el("div", "oo-actions oo-actions-inline");
  if (canSwitchAdmin) {
    const swAdmBtn = el("button", "oo-btn oo-btn-primary", "\uD83D\uDEE1 切至系统管理员操作");
    swAdmBtn.type = "button";
    swAdmBtn.setAttribute("data-oo-switch-admin-bindings", "1");
    swAdmBtn.addEventListener("click", () => onSwitchToAdmin());
    controls.appendChild(swAdmBtn);
  }
  if (canManage && typeof onToggleBindAgentForm === "function") {
    const addAgentBtn = el("button", state._bindAgentFormOpen ? "oo-btn" : "oo-btn oo-btn-primary", state._bindAgentFormOpen ? "收起绑定表单" : "+ 绑定外部智能体");
    addAgentBtn.type = "button";
    addAgentBtn.setAttribute("data-oo-bind-agent-toggle", "1");
    addAgentBtn.addEventListener("click", () => onToggleBindAgentForm());
    controls.appendChild(addAgentBtn);
  }
  const refBtn = el("button", "oo-btn", "↻ 刷新");
  refBtn.type = "button";
  refBtn.addEventListener("click", () => onRefresh && onRefresh());
  controls.appendChild(refBtn);
  const closeBtn = el("button", "oo-btn", "收起");
  closeBtn.type = "button";
  closeBtn.addEventListener("click", () => onClose && onClose());
  controls.appendChild(closeBtn);
  head.appendChild(controls);
  wrap.appendChild(head);
  if (state._issuedAgentLease) {
    wrap.appendChild(renderIssuedLeaseCard(el, state._issuedAgentLease, {
      onDismiss: () => onDismissIssuedLease && onDismissIssuedLease()
    }));
  }
  if (canManage && state._bindAgentFormOpen) {
    wrap.appendChild(renderBindAgentForm(el, state, data || {}, {
      onSubmit: (payload) => onBindExternalAgent && onBindExternalAgent(payload),
      onCancel: (opts) => {
        if (opts && opts.keepOpen) {
          if (onRender)
            onRender();
          return;
        }
        if (onToggleBindAgentForm)
          onToggleBindAgentForm();
      }
    }));
  }
  if (state._bindingsLoading) {
    wrap.appendChild(el("div", "oo-kv", "正在加载当前世界的槽位与绑定清单..."));
    return wrap;
  }
  if (state._bindingsError) {
    wrap.appendChild(el("div", "oo-kv oo-switcher-notice", state._bindingsError));
  }
  const items = Array.isArray(data && data.bindings) ? data.bindings : [];
  if (items.length === 0) {
    wrap.appendChild(el("div", "oo-kv", "当前世界暂无已登记的槽位绑定记录。"));
    return wrap;
  }
  const grouped = new Map;
  for (const b of items) {
    const k = String(b.slot_kind || "role");
    if (!grouped.has(k))
      grouped.set(k, []);
    grouped.get(k).push(b);
  }
  const orderedKinds = [
    ...SLOT_ORDER.filter((k) => grouped.has(k)),
    ...Array.from(grouped.keys()).filter((k) => !SLOT_ORDER.includes(k))
  ];
  const grid = el("div", "oo-bindings-grid");
  for (const kind of orderedKinds) {
    const list = grouped.get(kind) || [];
    const sec = el("div", "oo-bindings-sec");
    sec.appendChild(el("div", "oo-switcher-sec-title", `${SLOT_KIND_LABELS[kind] || kind}（${list.length}）`));
    for (const b of list) {
      const row = el("div", "oo-binding-row");
      row.setAttribute("data-oo-binding-id", b.binding_id || "");
      const info = el("div", "oo-binding-info");
      const bk = BOUND_KIND_BADGES[b.bound_kind] || BOUND_KIND_BADGES.human;
      const top = el("div", "oo-binding-top");
      top.appendChild(el("span", "oo-binding-name", `${bk.icon} ${b.bound_display_name || b.bound_world_uri}`));
      top.appendChild(el("span", "oo-badge oo-badge-federated", bk.label));
      const st = STATUS_LABELS[b.status] || { text: b.status || "", cls: "oo-pill" };
      top.appendChild(el("span", st.cls, st.text));
      info.appendChild(top);
      const metaParts = [`岗位/插槽：${b.slot_label || b.slot_name}`];
      if (b.contract_ref)
        metaParts.push(`契约单号：${b.contract_ref}`);
      if (b.rls_tags && Object.keys(b.rls_tags).length > 0) {
        metaParts.push(`数据范围：${Object.entries(b.rls_tags).map(([rk, rv]) => `${rk}=${rv}`).join(" / ")}`);
      }
      if (b.a2a_endpoint)
        metaParts.push(`A2A 回调：${b.a2a_endpoint}`);
      if (Number(b.active_lease_count || 0) > 0)
        metaParts.push(`有效租约：${Number(b.active_lease_count)}`);
      info.appendChild(el("div", "oo-kv", metaParts.join(" · ")));
      row.appendChild(info);
      if (canManage) {
        const acts = el("div", "oo-actions oo-actions-inline");
        if ((b.status === "pending" || b.status === "suspended") && typeof onAccept === "function") {
          const accBtn = el("button", "oo-btn oo-btn-primary", b.status === "suspended" ? "恢复生效" : "确认生效");
          accBtn.type = "button";
          accBtn.addEventListener("click", () => onAccept(b));
          acts.appendChild(accBtn);
        }
        if (b.status === "active" && typeof onSuspend === "function") {
          const susBtn = el("button", "oo-btn", "暂停");
          susBtn.type = "button";
          susBtn.addEventListener("click", () => onSuspend(b));
          acts.appendChild(susBtn);
        }
        if ((b.status === "active" || b.status === "pending" || b.status === "suspended") && typeof onRevoke === "function") {
          const revBtn = el("button", "oo-btn oo-btn-danger", "解除绑定");
          revBtn.type = "button";
          revBtn.addEventListener("click", () => onRevoke(b));
          acts.appendChild(revBtn);
        }
        row.appendChild(acts);
      }
      sec.appendChild(row);
    }
    grid.appendChild(sec);
  }
  wrap.appendChild(grid);
  return wrap;
}

// ../antigravity-openontology/ui/src/society_panel.js
var CAT_LABELS = {
  "": "全部",
  individual: "自然人",
  enterprise: "法人企业",
  institution: "制度机构"
};
var SOURCE_LABELS = {
  workspace: "工作区蓝图",
  stdlib: "标准本体库"
};
var STATUS_ZH = {
  active: { text: "正常存续", cls: "oo-pill oo-pill-ok" },
  pending: { text: "待确认", cls: "oo-pill oo-pill-warn" },
  suspended: { text: "已暂停", cls: "oo-pill oo-pill-warn" },
  revoked: { text: "已解除", cls: "oo-pill oo-pill-err" },
  archived: { text: "已注销", cls: "oo-pill oo-pill-err" },
  insolvent: { text: "资不抵债", cls: "oo-pill oo-pill-err" }
};
var SKILL_ZH = {
  general: "普工",
  skilled: "技工",
  engineer: "工程师",
  executive: "高管"
};
var CLEARING_STATUS_ZH = {
  delivered: { text: "已清算", cls: "oo-pill oo-pill-ok" },
  pending: { text: "在途待清算", cls: "oo-pill oo-pill-warn" },
  unknown_outcome: { text: "在途待清算", cls: "oo-pill oo-pill-warn" },
  definite_reject: { text: "拒收已退回", cls: "oo-pill oo-pill-err" },
  compensated: { text: "已冲正退回", cls: "oo-pill oo-pill-warn" }
};
var COLLAB_STATUS_ZH = {
  delivered: { text: "已送达", cls: "oo-pill oo-pill-ok" },
  pending: { text: "在途待送达", cls: "oo-pill oo-pill-warn" },
  unknown_outcome: { text: "在途待送达", cls: "oo-pill oo-pill-warn" },
  definite_reject: { text: "拒收已退回", cls: "oo-pill oo-pill-err" },
  compensated: { text: "已冲正退回", cls: "oo-pill oo-pill-warn" }
};
var COLLAB_VERB_ZH = [
  [/(^|_)(ping|heartbeat|health)(_|$)/i, "连通性探测"],
  [/(^|_)(lookup|query|get|find|list|fetch|read|search|resolve)(_|$)/i, "信息查询"],
  [/(^|_)(verify|check|validate|inspect|audit|auth)(_|$)/i, "核验校验"],
  [/(^|_)(register|enroll|onboard|bind|attach|link)(_|$)/i, "登记绑定"],
  [/(^|_)(record|log|report|append|post)(_|$)/i, "记录回传"],
  [/(^|_)(sync|push|pull|replicate|mirror)(_|$)/i, "状态同步"],
  [/(^|_)(notify|emit|publish|broadcast|alert)(_|$)/i, "事件通知"],
  [/(^|_)(submit|apply|request|propose|send|invoke)(_|$)/i, "协同请求"],
  [/(^|_)(ack|confirm|accept|approve|complete)(_|$)/i, "回执确认"],
  [/(^|_)(cancel|revoke|void|reject|unlink|detach)(_|$)/i, "撤回解除"],
  [/(^|_)(update|patch|modify|set)(_|$)/i, "变更同步"],
  [/(^|_)(create|issue|open|init|start)(_|$)/i, "创建派发"]
];
var MAX_VISIBLE_ROLES = 3;
function formatWorldRef(displayName, uri, isRegistered) {
  const rawUri = String(uri || "").trim();
  const dn = String(displayName || "").trim();
  if (dn && dn !== rawUri)
    return dn;
  if (!rawUri)
    return "-";
  const m = rawUri.match(/^world:\/\/([^/]+)\/(.+)$/);
  if (m) {
    const onto = m[1];
    const inst = m[2];
    return isRegistered === false ? `已注销主体（${onto} · ${inst}）` : `${onto} · ${inst}`;
  }
  return rawUri;
}
function formatSlotRef(slotLabel, slotName) {
  const lbl = String(slotLabel || "").trim();
  const raw = String(slotName || "").trim();
  if (lbl && lbl !== raw)
    return lbl;
  return raw || "-";
}
function formatCollaborationEvent(flow) {
  const explicit = String(flow && flow.operation_label || "").trim();
  if (explicit)
    return explicit;
  const op = String(flow && flow.operation || "").trim();
  if (op) {
    for (const [pat, zh] of COLLAB_VERB_ZH) {
      if (pat.test(op))
        return zh;
    }
  }
  return "业务协同事件";
}
function formatClearingAmount(raw) {
  const s = String(raw || "").trim();
  if (!s)
    return "";
  const num = Number(s);
  if (!Number.isFinite(num))
    return `¥${s}`;
  return `¥${num.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}
function formatFlowTime(iso) {
  const s = String(iso || "").trim();
  if (!s)
    return "";
  const m = s.match(/^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})/);
  return m ? `${m[1]} ${m[2]}` : s;
}
var NEGOTIATION_STATUS_ZH = {
  OPEN: { text: "洽谈中", cls: "oo-pill oo-pill-info" },
  WAITING_STAFF: { text: "待人工接管", cls: "oo-pill oo-pill-warn" },
  AGREED: { text: "已达成", cls: "oo-pill oo-pill-ok" },
  COMPLETED: { text: "已达成", cls: "oo-pill oo-pill-ok" },
  REJECTED: { text: "已终止", cls: "oo-pill oo-pill-err" },
  CLOSED: { text: "已完结", cls: "oo-pill" }
};
function cleanNegotiationPreview(raw) {
  const s = String(raw || "");
  if (!s)
    return "";
  return s.replace(/\r\n/g, `
`).split(`
`).map((ln) => ln.trim()).filter((ln) => ln && !/^\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?$/.test(ln)).map((ln) => ln.replace(/^#{1,6}\s+/, "").replace(/^>\s*/, "").replace(/^[-*+]\s+/, "")).join(" ").replace(/\[([^\]]+)\]\([^)]+\)/g, "$1").replace(/[`*_~]+/g, "").replace(/\|/g, " ").replace(/\s+/g, " ").trim();
}
function renderNegotiationThreadsSection(el, threads, onInspectThread) {
  const list = Array.isArray(threads) ? threads : [];
  if (list.length === 0)
    return null;
  const sec = el("div", "oo-soc-negotiation-sec");
  sec.setAttribute("data-oo-society-negotiations", "1");
  sec.appendChild(el("div", "oo-sec-title", `\uD83D\uDCAC 主体间洽谈实录（${list.length}）`));
  const rowsWrap = el("div", "oo-soc-flow-list");
  for (const t of list) {
    const row = el("div", "oo-soc-flow-row oo-soc-neg-row");
    row.setAttribute("data-oo-negotiation-thread", t.thread_id || "");
    const main = el("div", "oo-soc-flow-main");
    const targetLabel = t.public_role_label ? `${t.target_display_name || t.target_world_uri || "-"} · ${t.public_role_label}` : t.target_display_name || t.target_world_uri || "-";
    const titleLine = el("div", "oo-soc-neg-title-line");
    titleLine.appendChild(el("span", "oo-soc-flow-route", `${t.caller_display_name || t.caller_world_uri || "-"} ↔ ${targetLabel}`));
    if (t.thread_id) {
      const tidTag = el("span", "oo-thread-id-tag", t.thread_id);
      tidTag.setAttribute("data-oo-thread-id-badge", t.thread_id);
      titleLine.appendChild(tidTag);
    }
    main.appendChild(titleLine);
    const cleanPrev = cleanNegotiationPreview(t.last_text_preview);
    if (cleanPrev) {
      main.appendChild(el("div", "oo-kv oo-soc-neg-preview", cleanPrev));
    }
    const meta = el("div", "oo-soc-flow-meta");
    meta.appendChild(el("span", "oo-pill", `${Number(t.turn_count || 0)} 轮`));
    if (Number(t.receipts_count || 0) > 0) {
      meta.appendChild(el("span", "oo-pill oo-pill-info", `${Number(t.receipts_count)} 份回执`));
    }
    const stKey = String(t.status || "OPEN").toUpperCase();
    const st = NEGOTIATION_STATUS_ZH[stKey] || { text: t.status || "进行中", cls: "oo-pill" };
    meta.appendChild(el("span", st.cls, st.text));
    const ts = formatFlowTime(t.updated_at);
    if (ts)
      meta.appendChild(el("span", "oo-soc-flow-time", ts));
    if (typeof onInspectThread === "function") {
      const btn = el("button", "oo-btn oo-btn-sm", "查看/接管对话");
      btn.type = "button";
      btn.setAttribute("data-oo-inspect-negotiation", t.thread_id || "");
      btn.addEventListener("click", () => onInspectThread(t));
      meta.appendChild(btn);
    }
    row.append(main, meta);
    rowsWrap.appendChild(row);
  }
  sec.appendChild(rowsWrap);
  return sec;
}
function renderClearingFlowsSection(el, flows) {
  const sec = el("div", "oo-soc-clearing-sec");
  sec.setAttribute("data-oo-society-clearing-flows", "1");
  const list = Array.isArray(flows) ? flows : [];
  sec.appendChild(el("div", "oo-sec-title", `\uD83D\uDCB1 跨世界清算与协同流水（${list.length}）`));
  if (list.length === 0) {
    sec.appendChild(el("div", "oo-kv", "暂无跨世界清算流水"));
    return sec;
  }
  const rowsWrap = el("div", "oo-soc-flow-list");
  for (const f of list) {
    const row = el("div", "oo-soc-flow-row");
    row.setAttribute("data-oo-clearing-flow", f.message_id || "");
    const main = el("div", "oo-soc-flow-main");
    const isMonetary = f && (f.flow_kind === "clearing" || Boolean(f.amount));
    const leftDisp = isMonetary ? f.payer_display_name || f.from_display_name || formatWorldRef("", f.payer_world_uri || f.from_world_uri) : f.from_display_name || formatWorldRef("", f.from_world_uri);
    const rightDisp = isMonetary ? f.payee_display_name || f.to_display_name || formatWorldRef("", f.payee_world_uri || f.to_world_uri) : f.to_display_name || formatWorldRef("", f.to_world_uri);
    const routeLine = el("div", "oo-soc-flow-route-line");
    routeLine.appendChild(el("span", isMonetary ? "oo-pill oo-pill-info oo-soc-flow-kind" : "oo-pill oo-soc-flow-kind", isMonetary ? "资金清算" : "业务协同"));
    routeLine.appendChild(el("span", "oo-soc-flow-route", `${leftDisp} → ${rightDisp}`));
    main.appendChild(routeLine);
    if (!isMonetary) {
      const evtLabel = formatCollaborationEvent(f);
      const evtEl = el("div", "oo-kv oo-soc-flow-event", `事件类型：${evtLabel}（非资金流水）`);
      const techRef = [f.interface_name, f.operation].filter(Boolean).join(".");
      if (techRef)
        evtEl.title = techRef;
      main.appendChild(evtEl);
    }
    const meta = el("div", "oo-soc-flow-meta");
    if (isMonetary) {
      meta.appendChild(el("span", "oo-soc-flow-amt", formatClearingAmount(f.amount)));
    } else {
      meta.appendChild(el("span", "oo-soc-flow-nonmonetary", "无金额 · 协同"));
    }
    const stDict = isMonetary ? CLEARING_STATUS_ZH : COLLAB_STATUS_ZH;
    const st = stDict[f.status] || { text: f.status || "处理中", cls: "oo-pill" };
    meta.appendChild(el("span", st.cls, st.text));
    const ts = formatFlowTime(f.updated_at || f.created_at);
    if (ts)
      meta.appendChild(el("span", "oo-soc-flow-time", ts));
    row.append(main, meta);
    rowsWrap.appendChild(row);
  }
  sec.appendChild(rowsWrap);
  return sec;
}
function createSocietyCallbacks({ state, bridge, extractToolPayload, applyToolResult, render }) {
  const ensureUi = () => {
    if (!state._societyUi) {
      state._societyUi = {
        tab: "directory",
        query: "",
        category: "",
        selectedIds: [],
        selectedLabels: {},
        displayName: "",
        instanceId: "",
        targetCategory: "",
        lastCreated: null,
        confirmDeleteId: "",
        deletingId: ""
      };
    }
    if (!state._societyUi.selectedLabels || typeof state._societyUi.selectedLabels !== "object") {
      state._societyUi.selectedLabels = {};
    }
    return state._societyUi;
  };
  const loadSociety = async () => {
    if (!bridge || typeof bridge.callServerTool !== "function")
      return;
    const mySeq = (state._societyLoadReqSeq || 0) + 1;
    state._societyLoadReqSeq = mySeq;
    state._societyLoading = true;
    state._societyError = "";
    render();
    try {
      const res = extractToolPayload(await bridge.callServerTool({
        name: "world_ops",
        arguments: { op: "society_overview", ui_initiated: true }
      }));
      if (mySeq !== state._societyLoadReqSeq)
        return;
      state._societyLoading = false;
      if (res.error) {
        state._societyError = res.error.message || "无法加载虚拟社会总览";
        state._societyNotice = "";
      } else {
        const d = res.data || {};
        if (d.society)
          state.societyOverview = d.society;
        if (Array.isArray(d.sessions))
          state.sessions = d.sessions;
      }
    } catch (err) {
      if (mySeq !== state._societyLoadReqSeq)
        return;
      state._societyLoading = false;
      state._societyError = err && err.message || "无法加载虚拟社会总览";
      state._societyNotice = "";
    }
    render();
  };
  const loadRegistry = async () => {
    if (!bridge || typeof bridge.callServerTool !== "function")
      return;
    const ui = ensureUi();
    const mySeq = (state._societyRegReqSeq || 0) + 1;
    state._societyRegReqSeq = mySeq;
    state._societyRegLoading = true;
    state._societyError = "";
    render();
    try {
      const args = { op: "list_ontology_registry", ui_initiated: true };
      if (ui.query && ui.query.trim())
        args.query = ui.query.trim();
      if (ui.category)
        args.category = ui.category;
      const res = extractToolPayload(await bridge.callServerTool({ name: "world_ops", arguments: args }));
      if (mySeq !== state._societyRegReqSeq)
        return;
      state._societyRegLoading = false;
      if (res.error) {
        state._societyError = res.error.message || "无法加载本体论注册表";
        state._societyNotice = "";
      } else {
        const list = Array.isArray(res.data && res.data.entries) ? res.data.entries : [];
        state._societyRegistry = list;
        for (const item of list) {
          if (item && item.ontology_id) {
            const lbl = item.label || item.name || item.ontology_id;
            if (lbl)
              ui.selectedLabels[item.ontology_id] = lbl;
          }
        }
      }
    } catch (err) {
      if (mySeq !== state._societyRegReqSeq)
        return;
      state._societyRegLoading = false;
      state._societyError = err && err.message || "无法加载本体论注册表";
      state._societyNotice = "";
    }
    render();
  };
  const instantiateWorld = async () => {
    if (!bridge || typeof bridge.callServerTool !== "function")
      return;
    if (state._societySubmitting)
      return;
    const ui = ensureUi();
    if (!Array.isArray(ui.selectedIds) || ui.selectedIds.length === 0) {
      state._societyError = "请至少勾选 1 个本体论蓝图后再实例化";
      state._societyNotice = "";
      ui.lastCreated = null;
      render();
      return;
    }
    const rawInstId = String(ui.instanceId || "").trim();
    if (rawInstId && !/^[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}$/.test(rawInstId)) {
      state._societyError = `实例编号「${rawInstId}」格式不合法：仅允许英文字母、数字、下划线或连字符，且须以字母或数字开头（1–48 位），禁止包含路径分隔符、空格或特殊字符`;
      state._societyNotice = "";
      ui.lastCreated = null;
      render();
      return;
    }
    state._societySubmitting = true;
    state._societyError = "";
    state._societyNotice = "";
    ui.lastCreated = null;
    render();
    try {
      const args = {
        op: "instantiate_world",
        ontology_ids: [...ui.selectedIds],
        ui_initiated: true
      };
      if (ui.displayName && ui.displayName.trim())
        args.display_name = ui.displayName.trim();
      if (rawInstId)
        args.instance_id = rawInstId;
      if (ui.targetCategory)
        args.category = ui.targetCategory;
      const res = extractToolPayload(await bridge.callServerTool({ name: "world_ops", arguments: args }));
      state._societySubmitting = false;
      if (res.error) {
        state._societyError = res.error.message || "实例化世界模型失败";
        state._societyNotice = "";
        ui.lastCreated = null;
      } else {
        const d = res.data || {};
        if (d.society)
          state.societyOverview = d.society;
        if (Array.isArray(d.sessions))
          state.sessions = d.sessions;
        state._societyError = "";
        state._societyNotice = "";
        ui.lastCreated = d.world || null;
        ui.displayName = "";
        ui.instanceId = "";
        ui.targetCategory = "";
        ui.selectedIds = [];
        ui.selectedLabels = {};
      }
    } catch (err) {
      state._societySubmitting = false;
      state._societyError = err && err.message || "实例化世界模型失败";
      state._societyNotice = "";
      ui.lastCreated = null;
    }
    render();
  };
  const openWorld = async ({ instance_id = "", world_uri = "", role = "", actor_id = "", surface = "" } = {}) => {
    if (!bridge || typeof bridge.callServerTool !== "function")
      return;
    if (state._societyOpening)
      return;
    const ui = ensureUi();
    state._societyOpening = true;
    state._societyLoading = true;
    state._societyError = "";
    state._societyNotice = "";
    ui.lastCreated = null;
    render();
    try {
      const args = { op: "open_society_world", ui_initiated: true };
      if (instance_id)
        args.instance_id = instance_id;
      if (world_uri)
        args.world_uri = world_uri;
      if (role)
        args.role = role;
      if (actor_id)
        args.actor_id = actor_id;
      if (surface)
        args.surface = surface;
      const rawRes = await bridge.callServerTool({ name: "world_ops", arguments: args });
      const parsed = extractToolPayload(rawRes);
      state._societyOpening = false;
      state._societyLoading = false;
      if (parsed.error) {
        state._societyError = parsed.error.message || "无法进入该世界工作台";
        state._societyNotice = "";
        render();
        return;
      }
      state._societyOpen = false;
      state._bindingsOpen = false;
      if (state._counterChat)
        state._counterChat.open = false;
      if (state._staffQueue)
        state._staffQueue.open = false;
      state.history = [];
      applyToolResult(rawRes);
    } catch (err) {
      state._societyOpening = false;
      state._societyLoading = false;
      state._societyError = err && err.message || "无法进入该世界工作台";
      state._societyNotice = "";
      render();
    }
  };
  const deleteWorld = async (w) => {
    if (!bridge || typeof bridge.callServerTool !== "function" || !w || !w.instance_id)
      return;
    const ui = ensureUi();
    if (ui.deletingId)
      return;
    ui.deletingId = w.instance_id;
    state._societyError = "";
    state._societyNotice = "";
    ui.lastCreated = null;
    render();
    try {
      const res = extractToolPayload(await bridge.callServerTool({
        name: "world_ops",
        arguments: {
          op: "delete_society_world",
          instance_id: w.instance_id,
          reason: "在虚拟社会总控台主动注销世界实例",
          ui_initiated: true
        }
      }));
      ui.deletingId = "";
      if (res.error) {
        state._societyError = res.error.message || "删除世界实例失败";
        state._societyNotice = "";
        ui.lastCreated = null;
      } else {
        const d = res.data || {};
        ui.confirmDeleteId = "";
        if (d.society)
          state.societyOverview = d.society;
        if (Array.isArray(d.sessions)) {
          state.sessions = d.sessions;
          const activeGone = state.activeSessionId && !d.sessions.some((s) => s && s.session_id === state.activeSessionId);
          if (activeGone) {
            state.activeSessionId = d.sessions[0] ? d.sessions[0].session_id : null;
            state.currentCard = null;
          }
        }
        const delInfo = d.deleted || {};
        const revCnt = Number(delInfo.revoked_count || 0);
        const revNote = revCnt > 0 ? `，已自动吊销 ${revCnt} 条跨世界绑定` : "";
        state._societyError = "";
        ui.lastCreated = null;
        state._societyNotice = `✓ 已永久删除「${delInfo.display_name || w.display_name || w.instance_id}」（编号：${w.instance_id}${revNote}）`;
      }
    } catch (err) {
      ui.deletingId = "";
      state._societyError = err && err.message || "删除世界实例失败";
      state._societyNotice = "";
      ui.lastCreated = null;
    }
    render();
  };
  return { ensureUi, loadSociety, loadRegistry, instantiateWorld, openWorld, deleteWorld };
}
function renderWorldCard(el, w, { icon, openLabel, onOpen, onOpenPublic, onOpenChat, onRequestDelete, onConfirmDelete, onCancelDelete, isConfirmingDelete = false, isDeleting = false }) {
  const card = el("div", "oo-soc-item");
  card.setAttribute("data-oo-society-world", w.instance_id || w.world_uri || "");
  const top = el("div", "oo-soc-item-top");
  top.appendChild(el("span", "oo-soc-item-name", `${icon} ${w.display_name || w.ontology_name || w.instance_id}`));
  if (w.ontology_ids && w.ontology_ids.length > 1) {
    top.appendChild(el("span", "oo-badge oo-badge-role", `多本体组合 · ${w.ontology_ids.length}项`));
  }
  if (w.active_bindings_count > 0) {
    top.appendChild(el("span", "oo-pill oo-pill-info", `活跃绑定 ${w.active_bindings_count}`));
  }
  card.appendChild(top);
  const metaParts = [];
  if (w.instance_id)
    metaParts.push(`编号：${w.instance_id}`);
  if (w.ontology_name)
    metaParts.push(`本体：${w.ontology_name}`);
  if (metaParts.length > 0) {
    card.appendChild(el("div", "oo-kv oo-soc-card-meta", metaParts.join(" · ")));
  }
  const rolesList = Array.isArray(w.roles) ? w.roles : [];
  if (rolesList.length > 0) {
    const roleLabels = rolesList.map((r) => r && (r.label || r.name) || "").filter(Boolean);
    if (roleLabels.length <= MAX_VISIBLE_ROLES) {
      card.appendChild(el("div", "oo-kv oo-soc-roles-compact", `岗位：${roleLabels.join(" / ")}`));
    } else {
      const det = el("details", "oo-soc-roles-details");
      det.setAttribute("data-oo-roles-collapse", w.instance_id || w.world_uri || "");
      const preview = roleLabels.slice(0, MAX_VISIBLE_ROLES).join(" / ");
      const sum = el("summary", "oo-kv oo-soc-roles-summary", `岗位（共 ${roleLabels.length} 个）：${preview} 等 · 展开全部`);
      const allBox = el("div", "oo-soc-roles-all");
      for (const lbl of roleLabels) {
        allBox.appendChild(el("span", "oo-pill oo-soc-role-chip", lbl));
      }
      det.append(sum, allBox);
      card.appendChild(det);
    }
  }
  if (Array.isArray(w.unbound_requires) && w.unbound_requires.length > 0) {
    card.appendChild(el("div", "oo-soc-warn", `⚠ 尚有未接外部接口：${w.unbound_requires.join("、")}`));
  }
  const acts = el("div", "oo-actions oo-actions-inline");
  const btn = el("button", "oo-btn oo-btn-primary", openLabel || "进入工作台 →");
  btn.type = "button";
  btn.setAttribute("data-oo-open-world", w.instance_id || w.world_uri || "");
  btn.addEventListener("click", () => onOpen && onOpen(w));
  acts.appendChild(btn);
  if (typeof onOpenChat === "function" && Array.isArray(w.public_roles) && w.public_roles.length > 0) {
    const firstPr = w.public_roles[0];
    const chatBtn = el("button", "oo-btn", "\uD83D\uDCAC 联系柜台");
    chatBtn.type = "button";
    chatBtn.setAttribute("data-oo-chat-world", w.instance_id || w.world_uri || "");
    chatBtn.addEventListener("click", () => onOpenChat(w, firstPr));
    acts.appendChild(chatBtn);
  }
  if (typeof onOpenPublic === "function" && Array.isArray(w.public_services) && w.public_services.length > 0) {
    const pubBtn = el("button", "oo-btn", "\uD83E\uDDFE 自助服务");
    pubBtn.type = "button";
    pubBtn.setAttribute("data-oo-public-world", w.instance_id || w.world_uri || "");
    pubBtn.addEventListener("click", () => onOpenPublic(w));
    acts.appendChild(pubBtn);
  }
  if (typeof onRequestDelete === "function" && w.instance_id) {
    const delBtn = el("button", "oo-btn oo-btn-subtle oo-btn-danger-subtle", "\uD83D\uDDD1 删除");
    delBtn.type = "button";
    delBtn.setAttribute("data-oo-delete-world", w.instance_id);
    delBtn.title = `注销并永久删除「${w.display_name || w.instance_id}」`;
    delBtn.disabled = Boolean(isDeleting);
    delBtn.addEventListener("click", () => onRequestDelete(w));
    acts.appendChild(delBtn);
  }
  card.appendChild(acts);
  if (isConfirmingDelete && w.instance_id) {
    const cBox = el("div", "oo-soc-delete-confirm");
    cBox.setAttribute("data-oo-delete-confirm-box", w.instance_id);
    cBox.appendChild(el("div", "oo-soc-delete-msg", `⚠ 确认永久删除「${w.display_name || w.instance_id}」（${w.instance_id}）？将自动吊销该世界的全部跨世界绑定并清空其独立账本，不影响社会中其他世界。`));
    const cActs = el("div", "oo-actions oo-actions-inline");
    const cancelBtn = el("button", "oo-btn oo-btn-sm", "取消");
    cancelBtn.type = "button";
    cancelBtn.setAttribute("data-oo-delete-cancel", w.instance_id);
    cancelBtn.disabled = Boolean(isDeleting);
    cancelBtn.addEventListener("click", () => onCancelDelete && onCancelDelete(w));
    const okBtn = el("button", "oo-btn oo-btn-sm oo-btn-danger", isDeleting ? "正在删除..." : "确认永久删除");
    okBtn.type = "button";
    okBtn.setAttribute("data-oo-delete-confirm", w.instance_id);
    okBtn.disabled = Boolean(isDeleting);
    okBtn.addEventListener("click", () => {
      okBtn.disabled = true;
      cancelBtn.disabled = true;
      if (onConfirmDelete)
        onConfirmDelete(w);
    });
    cActs.append(cancelBtn, okBtn);
    cBox.appendChild(cActs);
    card.appendChild(cBox);
  }
  return card;
}
function renderSocietyPanel(el, state, cbs, { onClose } = {}) {
  const ui = cbs.ensureUi();
  const soc = state.societyOverview || {
    name: "默认虚拟社会",
    individual_hosts: [],
    individuals: [],
    enterprises: [],
    institutions: [],
    bindings: [],
    revocations: [],
    counts: { individuals: 0, individual_hosts: 0, enterprises: 0, institutions: 0, active_bindings: 0 }
  };
  const counts = soc.counts || {};
  const wrap = el("div", "oo-card-wrap oo-soc-wrap");
  wrap.setAttribute("data-oo-society-panel", "1");
  const head = el("div", "oo-head");
  head.appendChild(el("span", "oo-badge oo-badge-federated", "\uD83C\uDF10 虚拟社会"));
  head.appendChild(el("span", "oo-title", `${soc.name || "默认虚拟社会"} · 社会总控台`));
  const refBtn = el("button", "oo-btn", "↻ 刷新");
  refBtn.type = "button";
  refBtn.addEventListener("click", () => {
    state._societyError = "";
    state._societyNotice = "";
    cbs.loadSociety();
    if (ui.tab === "instantiate")
      cbs.loadRegistry();
  });
  head.appendChild(refBtn);
  if (state.currentCard && typeof onClose === "function" && (!Array.isArray(state.sessions) || state.sessions.length === 0 || state.hideSessionBar)) {
    const backBtn = el("button", "oo-btn", "返回当前工作台");
    backBtn.type = "button";
    backBtn.addEventListener("click", () => onClose());
    head.appendChild(backBtn);
  }
  wrap.appendChild(head);
  const sub = el("div", "oo-subbar oo-soc-stats");
  sub.appendChild(el("span", "oo-pill", `\uD83D\uDC64 自然人主体 ${counts.individuals || 0}`));
  sub.appendChild(el("span", "oo-pill", `\uD83C\uDFE2 法人与企业 ${counts.enterprises || 0}`));
  sub.appendChild(el("span", "oo-pill", `\uD83C\uDFDB 制度机构 ${counts.institutions || 0}`));
  sub.appendChild(el("span", "oo-pill oo-pill-info", `\uD83D\uDD17 生效跨世界绑定 ${counts.active_bindings || 0}`));
  wrap.appendChild(sub);
  const macroKpis = Array.isArray(soc.macro_kpis) ? soc.macro_kpis : [];
  if (macroKpis.length > 0) {
    const strip = el("div", "oo-wb-kpi-strip oo-soc-macro-strip");
    strip.setAttribute("data-oo-society-macro-kpis", "1");
    for (const k of macroKpis) {
      const isAlert = Boolean(k && k.alert);
      const kCard = el("div", "oo-wb-kpi-card oo-wb-kpi-static oo-soc-kpi-card" + (isAlert ? " oo-soc-kpi-alert" : ""), "");
      kCard.setAttribute("data-oo-society-kpi", k.label || "");
      kCard.appendChild(el("div", "oo-wb-kpi-label", k.label || ""));
      kCard.appendChild(el("div", "oo-wb-kpi-val" + (isAlert ? " oo-soc-kpi-val-alert" : ""), k.formatted_value || k.value || "0"));
      if (k.subtitle)
        kCard.appendChild(el("div", "oo-wb-kpi-sub", k.subtitle));
      strip.appendChild(kCard);
    }
    wrap.appendChild(strip);
  }
  const tabBar = el("div", "oo-soc-tabs");
  const tabs = [
    { key: "directory", label: "\uD83C\uDFDB 已注册主体名录" },
    { key: "instantiate", label: "➕ 从本体论注册表实例化" },
    { key: "audit", label: "\uD83D\uDD17 全社会绑定与撤权审计" }
  ];
  for (const t of tabs) {
    const tBtn = el("button", "oo-btn oo-soc-tab" + (ui.tab === t.key ? " oo-btn-primary" : ""), t.label);
    tBtn.type = "button";
    tBtn.setAttribute("data-oo-society-tab", t.key);
    tBtn.addEventListener("click", () => {
      ui.tab = t.key;
      ui.confirmDeleteId = "";
      ui.lastCreated = null;
      state._societyError = "";
      state._societyNotice = "";
      if (t.key === "instantiate" && !Array.isArray(state._societyRegistry)) {
        return cbs.loadRegistry();
      }
      return cbs.loadSociety();
    });
    tabBar.appendChild(tBtn);
  }
  wrap.appendChild(tabBar);
  const body = el("div", "oo-body");
  if (state._societyLoading) {
    body.appendChild(el("div", "oo-status-banner", "正在同步虚拟社会名录与状态..."));
  }
  if (state._societyError) {
    body.appendChild(el("div", "oo-status-banner oo-status-err", `⚠ ${state._societyError}`));
  } else if (state._societyNotice) {
    body.appendChild(el("div", "oo-status-banner oo-status-ok", state._societyNotice));
  }
  const deleteCardProps = (w) => ({
    onRequestDelete: (target) => {
      ui.confirmDeleteId = ui.confirmDeleteId === target.instance_id ? "" : target.instance_id;
      state._societyError = "";
      state._societyNotice = "";
      if (typeof cbs.onLocalRender === "function")
        cbs.onLocalRender();
    },
    onCancelDelete: () => {
      ui.confirmDeleteId = "";
      if (typeof cbs.onLocalRender === "function")
        cbs.onLocalRender();
    },
    onConfirmDelete: (target) => cbs.deleteWorld(target),
    isConfirmingDelete: Boolean(w.instance_id && ui.confirmDeleteId === w.instance_id),
    isDeleting: Boolean(w.instance_id && ui.deletingId === w.instance_id)
  });
  if (ui.tab === "directory") {
    const indHosts = Array.isArray(soc.individual_hosts) ? soc.individual_hosts : [];
    const individuals = Array.isArray(soc.individuals) ? soc.individuals : [];
    const enterprises = Array.isArray(soc.enterprises) ? soc.enterprises : [];
    const institutions = Array.isArray(soc.institutions) ? soc.institutions : [];
    const totalWorlds = indHosts.length + individuals.length + enterprises.length + institutions.length;
    if (totalWorlds === 0) {
      const emptyBox = el("div", "oo-empty");
      emptyBox.appendChild(el("div", "oo-empty-title", "虚拟社会尚未注册任何世界主体"));
      emptyBox.appendChild(el("div", "", "所有自然人、法人企业与公共机构均需注册到本虚拟社会后才可开展跨世界聘任、发薪与协同。请点击下方按钮，从本体论注册表勾选 1 个或多个本体论立即实例化。"));
      const ctaBar = el("div", "oo-actions");
      ctaBar.style.justifyContent = "center";
      const ctaBtn = el("button", "oo-btn oo-btn-primary", "➕ 从本体论注册表实例化第一个世界");
      ctaBtn.type = "button";
      ctaBtn.setAttribute("data-oo-society-cta", "instantiate");
      ctaBtn.addEventListener("click", () => {
        ui.tab = "instantiate";
        return cbs.loadRegistry();
      });
      ctaBar.appendChild(ctaBtn);
      emptyBox.appendChild(ctaBar);
      body.appendChild(emptyBox);
    } else {
      body.appendChild(el("div", "oo-sec-title", `\uD83D\uDC64 自然人主体与登记台（${individuals.length} 名自然人 · ${indHosts.length} 个登记台）`));
      const indGrid = el("div", "oo-soc-grid");
      for (const host of indHosts) {
        indGrid.appendChild(renderWorldCard(el, host, {
          icon: "\uD83E\uDEAA",
          openLabel: "进入自然人登记台 →",
          onOpen: (w) => cbs.openWorld({ instance_id: w.instance_id, world_uri: w.world_uri }),
          ...deleteCardProps(host)
        }));
      }
      for (const p of individuals) {
        const card = el("div", "oo-soc-item");
        card.setAttribute("data-oo-society-person", p.instance_id || p.world_uri || "");
        const top = el("div", "oo-soc-item-top");
        top.appendChild(el("span", "oo-soc-item-name", `\uD83D\uDC64 ${p.display_name || p.instance_id}`));
        const stInfo = STATUS_ZH[p.status] || { text: p.status || "正常", cls: "oo-pill" };
        top.appendChild(el("span", stInfo.cls, stInfo.text));
        if (p.active_bindings_count > 0) {
          top.appendChild(el("span", "oo-pill oo-pill-info", `在岗绑定 ${p.active_bindings_count}`));
        }
        card.appendChild(top);
        const prof = p.profile || {};
        const pMeta = [];
        if (prof.person_id)
          pMeta.push(`编号：${prof.person_id}`);
        if (prof.skill_tier)
          pMeta.push(`技能：${SKILL_ZH[prof.skill_tier] || prof.skill_tier}`);
        if (pMeta.length > 0)
          card.appendChild(el("div", "oo-kv", pMeta.join(" · ")));
        const acts = el("div", "oo-actions oo-actions-inline");
        const enterBtn = el("button", "oo-btn oo-btn-primary", "以本人视角进入 →");
        enterBtn.type = "button";
        enterBtn.setAttribute("data-oo-open-person", p.instance_id || p.world_uri || "");
        enterBtn.addEventListener("click", () => cbs.openWorld({
          world_uri: p.world_uri,
          role: p.subject_role || "",
          actor_id: p.subject_actor_id || ""
        }));
        acts.appendChild(enterBtn);
        if (typeof cbs.onOpenCounterChat === "function" && Array.isArray(p.public_roles) && p.public_roles.length > 0) {
          const pr = p.public_roles[0];
          const chatBtn = el("button", "oo-btn", "\uD83D\uDCAC 发私聊");
          chatBtn.type = "button";
          chatBtn.setAttribute("data-oo-chat-person", p.instance_id || p.world_uri || "");
          chatBtn.addEventListener("click", () => cbs.onOpenCounterChat({
            world_uri: p.world_uri,
            target_display_name: p.display_name || p.instance_id,
            public_role: pr.name,
            public_role_label: pr.label || pr.name,
            is_private_chat: true
          }));
          acts.appendChild(chatBtn);
        }
        card.appendChild(acts);
        indGrid.appendChild(card);
      }
      if (indGrid.children.length === 0) {
        body.appendChild(el("div", "oo-kv", "暂无已注册自然人主体，可在「从本体论注册表实例化」中创建自然人登记台。"));
      } else {
        body.appendChild(indGrid);
      }
      body.appendChild(el("div", "oo-sec-title", `\uD83C\uDFE2 法人与企业主体（${enterprises.length}）`));
      if (enterprises.length === 0) {
        body.appendChild(el("div", "oo-kv", "暂无已注册企业主体，可前往本体论注册表实例化一个或多个门店/公司世界。"));
      } else {
        const entGrid = el("div", "oo-soc-grid");
        for (const e of enterprises) {
          entGrid.appendChild(renderWorldCard(el, e, {
            icon: "\uD83C\uDFE2",
            openLabel: "进入工作台 →",
            onOpen: (w) => cbs.openWorld({ instance_id: w.instance_id, world_uri: w.world_uri }),
            onOpenPublic: (w) => cbs.openWorld({ instance_id: w.instance_id, world_uri: w.world_uri, surface: "public" }),
            onOpenChat: typeof cbs.onOpenCounterChat === "function" ? (w, pr) => cbs.onOpenCounterChat({
              instance_id: w.instance_id,
              world_uri: w.world_uri,
              target_display_name: w.display_name || w.ontology_name || w.instance_id,
              public_role: pr.name,
              public_role_label: pr.label || pr.name,
              is_private_chat: false
            }) : null,
            ...deleteCardProps(e)
          }));
        }
        body.appendChild(entGrid);
      }
      if (institutions.length > 0) {
        body.appendChild(el("div", "oo-sec-title", `\uD83C\uDFDB 公共与制度机构（${institutions.length}）`));
        const instGrid = el("div", "oo-soc-grid");
        for (const ins of institutions) {
          instGrid.appendChild(renderWorldCard(el, ins, {
            icon: "\uD83C\uDFDB",
            openLabel: "进入机构工作台 →",
            onOpen: (w) => cbs.openWorld({ instance_id: w.instance_id, world_uri: w.world_uri }),
            onOpenPublic: (w) => cbs.openWorld({ instance_id: w.instance_id, world_uri: w.world_uri, surface: "public" }),
            onOpenChat: typeof cbs.onOpenCounterChat === "function" ? (w, pr) => cbs.onOpenCounterChat({
              instance_id: w.instance_id,
              world_uri: w.world_uri,
              target_display_name: w.display_name || w.ontology_name || w.instance_id,
              public_role: pr.name,
              public_role_label: pr.label || pr.name,
              is_private_chat: false
            }) : null,
            ...deleteCardProps(ins)
          }));
        }
        body.appendChild(instGrid);
      }
      const negSec = renderNegotiationThreadsSection(el, soc.negotiation_threads, typeof cbs.onOpenCounterChat === "function" ? (t) => cbs.onOpenCounterChat({
        world_uri: t.target_world_uri,
        target_display_name: t.target_display_name || t.target_world_uri,
        public_role: t.public_role,
        public_role_label: t.public_role_label || t.public_role,
        caller_world_uri: t.caller_world_uri,
        caller_display_name: t.caller_display_name || t.caller_world_uri,
        thread_id: t.thread_id,
        is_private_chat: false
      }) : null);
      if (negSec)
        body.appendChild(negSec);
      body.appendChild(renderClearingFlowsSection(el, soc.clearing_flows));
    }
  } else if (ui.tab === "instantiate") {
    if (!state._societyError && !state._societyNotice && ui.lastCreated) {
      const okBox = el("div", "oo-status-banner oo-status-ok");
      okBox.appendChild(el("span", "", `✓ 已在虚拟社会中成功实例化「${ui.lastCreated.display_name}」（编号：${ui.lastCreated.instance_id}）`));
      const goBtn = el("button", "oo-btn oo-btn-primary", "立即进入该世界工作台 →");
      goBtn.type = "button";
      goBtn.setAttribute("data-oo-enter-created", ui.lastCreated.instance_id || "");
      const createdRef = ui.lastCreated;
      goBtn.addEventListener("click", () => cbs.openWorld({ instance_id: createdRef.instance_id, world_uri: createdRef.world_uri }));
      okBox.appendChild(goBtn);
      body.appendChild(okBox);
    }
    const filterBar = el("div", "oo-soc-filter");
    const searchInp = el("input", "oo-input");
    searchInp.type = "text";
    searchInp.placeholder = "搜索本体论名称、业务域或标签...";
    searchInp.value = ui.query || "";
    searchInp.setAttribute("data-oo-registry-search", "1");
    searchInp.addEventListener("input", () => {
      ui.query = searchInp.value;
    });
    searchInp.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter")
        cbs.loadRegistry();
    });
    const searchBtn = el("button", "oo-btn", "搜索");
    searchBtn.type = "button";
    searchBtn.addEventListener("click", () => cbs.loadRegistry());
    filterBar.append(searchInp, searchBtn);
    const catRow = el("div", "oo-actions oo-actions-inline");
    for (const [ck, clbl] of Object.entries(CAT_LABELS)) {
      const cBtn = el("button", "oo-btn" + (ui.category === ck ? " oo-btn-primary" : ""), clbl);
      cBtn.type = "button";
      cBtn.addEventListener("click", () => {
        ui.category = ck;
        cbs.loadRegistry();
      });
      catRow.appendChild(cBtn);
    }
    body.append(filterBar, catRow);
    if (state._societyRegLoading) {
      body.appendChild(el("div", "oo-kv", "正在扫描工作区与标准本体论注册表..."));
    } else {
      const entries = Array.isArray(state._societyRegistry) ? state._societyRegistry : [];
      body.appendChild(el("div", "oo-sec-title", `步骤 1：勾选 1 个或多个本体论蓝图（共找到 ${entries.length} 个，多选将自动组合校验）`));
      const listEl = el("div", "oo-soc-reg-list");
      for (const entry of entries) {
        if (entry && entry.ontology_id) {
          const entryLbl = entry.label || entry.name || entry.ontology_id;
          if (entryLbl)
            ui.selectedLabels[entry.ontology_id] = entryLbl;
        }
        const checked = ui.selectedIds.includes(entry.ontology_id);
        const row = el("label", "oo-soc-reg-row" + (checked ? " oo-soc-reg-row-sel" : ""));
        row.setAttribute("data-oo-registry-item", entry.ontology_id);
        const cb = el("input", "oo-soc-checkbox");
        cb.type = "checkbox";
        cb.checked = checked;
        cb.value = entry.ontology_id;
        cb.addEventListener("change", () => {
          if (cb.checked) {
            if (!ui.selectedIds.includes(entry.ontology_id))
              ui.selectedIds.push(entry.ontology_id);
            ui.selectedLabels[entry.ontology_id] = entry.label || entry.name || entry.ontology_id;
          } else {
            ui.selectedIds = ui.selectedIds.filter((id) => id !== entry.ontology_id);
          }
          state._societyError = "";
          cbs.loadSociety && renderNow();
        });
        const info = el("div", "oo-soc-reg-info");
        const topLine = el("div", "oo-soc-item-top");
        topLine.appendChild(el("span", "oo-soc-item-name", entry.label || entry.name));
        topLine.appendChild(el("span", "oo-pill", `${SOURCE_LABELS[entry.source] || entry.source}${entry.layer && entry.source === "stdlib" ? ` · ${entry.layer}` : ""}`));
        topLine.appendChild(el("span", entry.has_runtime ? "oo-pill oo-pill-ok" : "oo-pill oo-pill-info", entry.has_runtime ? "含预置运行态" : "纯蓝图·自动装配"));
        info.appendChild(topLine);
        if (entry.description) {
          info.appendChild(el("div", "oo-kv", entry.description));
        }
        const subMeta = [`业务对象 ${entry.entity_count || 0}`, `内部岗位 ${entry.role_count || 0}`];
        if (Array.isArray(entry.requires_services) && entry.requires_services.length > 0) {
          subMeta.push(`依赖外部接口：${entry.requires_services.join("、")}`);
        }
        info.appendChild(el("div", "oo-kv", subMeta.join(" · ")));
        row.append(cb, info);
        listEl.appendChild(row);
      }
      body.appendChild(listEl);
      body.appendChild(el("div", "oo-sec-title", "步骤 2：填写新世界实例名称与编号并注册"));
      const labelById = new Map(entries.map((e) => [e.ontology_id, e.label || e.name || e.ontology_id]));
      const selLabels = ui.selectedIds.map((id) => ui.selectedLabels[id] || labelById.get(id) || id);
      const selBar = el("div", "oo-kv oo-soc-sel-bar");
      selBar.setAttribute("data-oo-selected-summary", "1");
      const selSummary = ui.selectedIds.length === 0 ? "尚未勾选本体论（请在上方勾选 1 个或多个）" : `已选 ${ui.selectedIds.length} 个本体论：${selLabels.join(" + ")}${ui.selectedIds.length > 1 ? "（将执行多本体组合冲突校验）" : ""}`;
      selBar.appendChild(el("div", "oo-soc-sel-text", selSummary));
      if (ui.selectedIds.length > 0) {
        const chipsWrap = el("div", "oo-soc-sel-chips");
        ui.selectedIds.forEach((id, idx) => {
          const disp = selLabels[idx];
          const chip = el("span", "oo-pill oo-pill-info oo-soc-sel-chip");
          chip.setAttribute("data-oo-selected-chip", id);
          if (disp !== id)
            chip.title = id;
          chip.appendChild(el("span", "", disp));
          const rmBtn = el("button", "oo-soc-sel-chip-rm", "×");
          rmBtn.type = "button";
          rmBtn.setAttribute("aria-label", `移除已选本体 ${disp}`);
          rmBtn.setAttribute("data-oo-selected-remove", id);
          rmBtn.addEventListener("click", () => {
            ui.selectedIds = ui.selectedIds.filter((item) => item !== id);
            renderNow();
          });
          chip.appendChild(rmBtn);
          chipsWrap.appendChild(chip);
        });
        selBar.appendChild(chipsWrap);
      }
      body.appendChild(selBar);
      const formGrid = el("div", "oo-soc-form-grid");
      const nameWrap = el("label", "oo-soc-field oo-soc-field-wide");
      nameWrap.appendChild(el("span", "oo-kv-k", "实例名称（展示给业务人员）"));
      const nameInp = el("input", "oo-input");
      nameInp.type = "text";
      nameInp.placeholder = "例如：静安门店 / 星河商贸集团（留空自动生成）";
      nameInp.value = ui.displayName || "";
      nameInp.setAttribute("data-oo-inst-display-name", "1");
      nameInp.addEventListener("input", () => {
        ui.displayName = nameInp.value;
      });
      nameWrap.appendChild(nameInp);
      const idWrap = el("label", "oo-soc-field");
      idWrap.appendChild(el("span", "oo-kv-k", "实例编号（可选，英文字母/数字/下划线）"));
      const idInp = el("input", "oo-input");
      idInp.type = "text";
      idInp.placeholder = "例如：jingan_branch（留空自动生成）";
      idInp.value = ui.instanceId || "";
      idInp.setAttribute("data-oo-inst-id", "1");
      idInp.addEventListener("input", () => {
        ui.instanceId = idInp.value;
      });
      idWrap.appendChild(idInp);
      const catWrap = el("label", "oo-soc-field oo-soc-field-cat");
      catWrap.appendChild(el("span", "oo-kv-k", "主体类别"));
      const catSel = el("select", "oo-input");
      catSel.setAttribute("data-oo-inst-category", "1");
      for (const [val, lbl] of [
        ["", "自动识别"],
        ["individual", "自然人主体 / 登记台"],
        ["enterprise", "法人与企业主体"],
        ["institution", "公共与制度机构"]
      ]) {
        const opt = el("option", "", lbl);
        opt.value = val;
        if (ui.targetCategory === val)
          opt.selected = true;
        catSel.appendChild(opt);
      }
      catSel.addEventListener("change", () => {
        ui.targetCategory = catSel.value;
      });
      catWrap.appendChild(catSel);
      formGrid.append(nameWrap, idWrap, catWrap);
      body.appendChild(formGrid);
      const submitBar = el("div", "oo-actions");
      const subBtn = el("button", "oo-btn oo-btn-primary", state._societySubmitting ? "正在校验并实例化..." : "\uD83D\uDE80 实例化并注册到虚拟社会");
      subBtn.type = "button";
      subBtn.disabled = Boolean(state._societySubmitting) || ui.selectedIds.length === 0;
      subBtn.setAttribute("data-oo-inst-submit", "1");
      subBtn.addEventListener("click", () => {
        if (state._societySubmitting)
          return;
        subBtn.disabled = true;
        cbs.instantiateWorld();
      });
      submitBar.appendChild(subBtn);
      body.appendChild(submitBar);
    }
  } else {
    const bindings = Array.isArray(soc.bindings) ? soc.bindings : [];
    const revocations = Array.isArray(soc.revocations) ? soc.revocations : [];
    body.appendChild(el("div", "oo-sec-title", `\uD83D\uDD17 全社会跨世界槽位绑定（${bindings.length}）`));
    if (bindings.length === 0) {
      body.appendChild(el("div", "oo-kv", "当前虚拟社会尚无跨世界绑定记录。"));
    } else {
      for (const b of bindings) {
        const row = el("div", "oo-binding-row");
        const info = el("div", "oo-binding-info");
        const top = el("div", "oo-binding-top");
        const dirLbl = b.direction === "inward" ? "对内进驻" : "对下依赖";
        top.appendChild(el("span", "oo-badge oo-badge-federated", dirLbl));
        const boundDisp = formatWorldRef(b.bound_display_name, b.bound_world_uri, b.bound_registered);
        const hostDisp = formatWorldRef(b.host_display_name, b.host_world_uri, b.host_registered);
        const bindNameEl = el("span", "oo-binding-name", `${boundDisp} → ${hostDisp}`);
        if (b.bound_world_uri || b.host_world_uri) {
          bindNameEl.title = `${b.bound_world_uri || ""} → ${b.host_world_uri || ""}`;
        }
        top.appendChild(bindNameEl);
        const st = STATUS_ZH[b.status] || { text: b.status || "", cls: "oo-pill" };
        top.appendChild(el("span", st.cls, st.text));
        info.appendChild(top);
        const slotDisp = formatSlotRef(b.slot_label, b.slot_name);
        const slotKeyLbl = b.direction === "inward" ? "岗位" : "插槽";
        const parts = [`${slotKeyLbl}：${slotDisp}`];
        if (b.contract_ref)
          parts.push(`契约单号：${b.contract_ref}`);
        if (b.revoked_reason)
          parts.push(`解除原因：${b.revoked_reason}`);
        const detailEl = el("div", "oo-kv", parts.join(" · "));
        if (b.slot_name && slotDisp !== b.slot_name)
          detailEl.title = `slot: ${b.slot_name}`;
        info.appendChild(detailEl);
        row.appendChild(info);
        body.appendChild(row);
      }
    }
    body.appendChild(el("div", "oo-sec-title", `\uD83D\uDED1 权威吊销记录 CRL（${revocations.length}）`));
    if (revocations.length === 0) {
      body.appendChild(el("div", "oo-kv", "暂无跨世界撤权吊销记录。"));
    } else {
      for (const r of revocations) {
        const row = el("div", "oo-binding-row");
        const info = el("div", "oo-binding-info");
        const rBoundDisp = formatWorldRef(r.bound_display_name, r.bound_world_uri, r.bound_registered);
        const rHostDisp = formatWorldRef(r.host_display_name, r.host_world_uri, r.host_registered);
        const rSlotDisp = formatSlotRef(r.slot_label, r.slot_name);
        const rNameEl = el("div", "oo-binding-name", `${rBoundDisp} ✕ ${rHostDisp}（${rSlotDisp}）`);
        if (r.bound_world_uri || r.host_world_uri || r.slot_name) {
          rNameEl.title = `${r.bound_world_uri || ""} ✕ ${r.host_world_uri || ""} (${r.slot_name || ""})`;
        }
        info.appendChild(rNameEl);
        const revokerDisp = r.revoked_by ? formatWorldRef(r.revoked_by_display_name, r.revoked_by) : "-";
        const revTime = formatFlowTime(r.revoked_at) || "-";
        const metaEl = el("div", "oo-kv", `发起方：${revokerDisp} · 原因：${r.reason || "-"} · 时间：${revTime}`);
        if (r.revoked_by && revokerDisp !== r.revoked_by)
          metaEl.title = r.revoked_by;
        info.appendChild(metaEl);
        row.appendChild(info);
        body.appendChild(row);
      }
    }
    const negAuditSec = renderNegotiationThreadsSection(el, soc.negotiation_threads, typeof cbs.onOpenCounterChat === "function" ? (t) => cbs.onOpenCounterChat({
      world_uri: t.target_world_uri,
      target_display_name: t.target_display_name || t.target_world_uri,
      public_role: t.public_role,
      public_role_label: t.public_role_label || t.public_role,
      caller_world_uri: t.caller_world_uri,
      caller_display_name: t.caller_display_name || t.caller_world_uri,
      thread_id: t.thread_id,
      is_private_chat: false
    }) : null);
    if (negAuditSec)
      body.appendChild(negAuditSec);
    body.appendChild(renderClearingFlowsSection(el, soc.clearing_flows));
  }
  function renderNow() {
    if (typeof cbs.onLocalRender === "function")
      cbs.onLocalRender();
  }
  wrap.appendChild(body);
  return wrap;
}

// ../antigravity-openontology/ui/src/counter_chat.js
var MODE_META = {
  ai: { badge: "\uD83E\uDD16 AI 接待", cls: "oo-pill oo-pill-info" },
  human: { badge: "\uD83D\uDC64 人工接管", cls: "oo-pill oo-pill-warn" }
};
var THREAD_STATUS_ZH = {
  OPEN: { text: "进行中", cls: "oo-pill oo-pill-info" },
  WAITING_STAFF: { text: "待人工回复", cls: "oo-pill oo-pill-warn" },
  AGREED: { text: "已达成", cls: "oo-pill oo-pill-ok" },
  COMPLETED: { text: "已达成", cls: "oo-pill oo-pill-ok" },
  REJECTED: { text: "已终止", cls: "oo-pill oo-pill-err" },
  CLOSED: { text: "已完结", cls: "oo-pill" }
};
function createCounterChatCallbacks({ state, bridge, extractToolPayload, render }) {
  const ensureChat = () => {
    if (!state._counterChat) {
      state._counterChat = {
        open: false,
        loading: false,
        sending: false,
        error: "",
        worldUri: "",
        instanceId: "",
        sessionId: "",
        targetDisplayName: "",
        publicRole: "",
        publicRoleLabel: "",
        callerWorldUri: "ext:visitor",
        callerDisplayName: "访客",
        isPrivateChat: false,
        thread: null,
        turns: [],
        draft: ""
      };
    }
    return state._counterChat;
  };
  const ensureQueue = () => {
    if (!state._staffQueue) {
      state._staffQueue = {
        open: false,
        loading: false,
        sending: false,
        error: "",
        managedRoles: [],
        threads: [],
        selectedThreadId: "",
        replyDrafts: {}
      };
    }
    return state._staffQueue;
  };
  const buildCallerRouteArgs = (chat) => {
    const args = { ui_initiated: true };
    if (chat.worldUri)
      args.world_uri = chat.worldUri;
    else if (chat.instanceId)
      args.instance_id = chat.instanceId;
    else if (chat.sessionId)
      args.session_id = chat.sessionId;
    else if (state.activeSessionId)
      args.session_id = state.activeSessionId;
    if (chat.publicRole)
      args.public_role = chat.publicRole;
    if (chat.callerWorldUri)
      args.caller_world_uri = chat.callerWorldUri;
    if (chat.callerDisplayName)
      args.caller_display_name = chat.callerDisplayName;
    return args;
  };
  const openCounterChat = async ({
    world_uri = "",
    instance_id = "",
    session_id = "",
    target_display_name = "",
    public_role = "",
    public_role_label = "",
    caller_world_uri = "ext:visitor",
    caller_display_name = "访客",
    thread_id = "",
    is_private_chat = false
  } = {}) => {
    if (!bridge || typeof bridge.callServerTool !== "function")
      return;
    const chat = ensureChat();
    const queue = ensureQueue();
    queue.open = false;
    state._bindingsOpen = false;
    chat.open = true;
    chat.loading = true;
    chat.sending = false;
    chat.error = "";
    chat.worldUri = world_uri || "";
    chat.instanceId = instance_id || "";
    chat.sessionId = session_id || "";
    chat.targetDisplayName = target_display_name || instance_id || world_uri || "对外柜台";
    chat.publicRole = public_role || "";
    chat.publicRoleLabel = public_role_label || public_role || "对外接待";
    chat.callerWorldUri = caller_world_uri || "ext:visitor";
    chat.callerDisplayName = caller_display_name || "访客";
    chat.isPrivateChat = Boolean(is_private_chat);
    chat.thread = null;
    chat.turns = [];
    chat.draft = "";
    render();
    try {
      let loaded = false;
      if (thread_id) {
        const listArgs = { ...buildCallerRouteArgs(chat), op: "counter_list_threads", thread_id };
        const lres = extractToolPayload(await bridge.callServerTool({ name: "world_ops", arguments: listArgs }));
        if (!lres.error) {
          const ld = lres.data || {};
          const match = Array.isArray(ld.threads) && ld.threads.find((t) => t && t.thread_id === thread_id);
          if (match) {
            chat.thread = match;
            chat.turns = Array.isArray(match.turns) ? match.turns : [];
            if (ld.target_display_name)
              chat.targetDisplayName = ld.target_display_name;
            if (match.public_role)
              chat.publicRole = match.public_role;
            if (match.public_role_label)
              chat.publicRoleLabel = match.public_role_label;
            loaded = true;
          }
        }
      }
      if (!loaded) {
        const args = { ...buildCallerRouteArgs(chat), op: "counter_open_thread" };
        const res = extractToolPayload(await bridge.callServerTool({ name: "world_ops", arguments: args }));
        if (res.error) {
          chat.error = res.error.message || "无法开启对话会话";
        } else {
          const d = res.data || {};
          chat.thread = d.thread || null;
          chat.turns = Array.isArray(d.turns) ? d.turns : [];
          if (d.target_display_name)
            chat.targetDisplayName = d.target_display_name;
          if (chat.thread && chat.thread.public_role)
            chat.publicRole = chat.thread.public_role;
          if (chat.thread && chat.thread.public_role_label)
            chat.publicRoleLabel = chat.thread.public_role_label;
        }
      }
      chat.loading = false;
    } catch (err) {
      chat.loading = false;
      chat.error = err && err.message || "无法开启对话会话";
    }
    render();
  };
  const sendCounterMessage = async (rawText) => {
    if (!bridge || typeof bridge.callServerTool !== "function")
      return;
    const chat = ensureChat();
    if (chat.sending || chat.loading)
      return;
    const text = String(rawText !== undefined ? rawText : chat.draft || "").trim();
    if (!text)
      return;
    if (!chat.thread || !chat.thread.thread_id) {
      chat.error = "对话线程尚未就绪，请先刷新重试";
      render();
      return;
    }
    chat.sending = true;
    chat.error = "";
    chat.draft = "";
    render();
    try {
      const args = {
        ...buildCallerRouteArgs(chat),
        op: "counter_send_message",
        thread_id: chat.thread.thread_id,
        message: text
      };
      const res = extractToolPayload(await bridge.callServerTool({ name: "world_ops", arguments: args }));
      chat.sending = false;
      if (res.error) {
        chat.error = res.error.message || "消息发送失败";
        chat.draft = text;
      } else {
        const d = res.data || {};
        if (d.thread)
          chat.thread = d.thread;
        if (Array.isArray(d.turns))
          chat.turns = d.turns;
      }
    } catch (err) {
      chat.sending = false;
      chat.error = err && err.message || "消息发送失败";
      chat.draft = text;
    }
    render();
  };
  const refreshCounterThread = async () => {
    if (!bridge || typeof bridge.callServerTool !== "function")
      return;
    const chat = ensureChat();
    if (!chat.thread || !chat.thread.thread_id)
      return;
    chat.loading = true;
    chat.error = "";
    render();
    try {
      const args = {
        ...buildCallerRouteArgs(chat),
        op: "counter_list_threads",
        thread_id: chat.thread.thread_id
      };
      const res = extractToolPayload(await bridge.callServerTool({ name: "world_ops", arguments: args }));
      chat.loading = false;
      if (res.error) {
        chat.error = res.error.message || "无法刷新对话记录";
      } else {
        const d = res.data || {};
        const match = Array.isArray(d.threads) && d.threads[0];
        if (match) {
          chat.thread = match;
          chat.turns = Array.isArray(match.turns) ? match.turns : [];
        }
      }
    } catch (err) {
      chat.loading = false;
      chat.error = err && err.message || "无法刷新对话记录";
    }
    render();
  };
  const closeCounterChat = () => {
    const chat = ensureChat();
    chat.open = false;
    chat.error = "";
    render();
  };
  const loadStaffQueue = async () => {
    if (!state.activeSessionId || !bridge || typeof bridge.callServerTool !== "function")
      return;
    const q = ensureQueue();
    q.loading = true;
    q.error = "";
    render();
    try {
      const res = extractToolPayload(await bridge.callServerTool({
        name: "world_ops",
        arguments: { session_id: state.activeSessionId, op: "counter_list_threads", ui_initiated: true }
      }));
      q.loading = false;
      if (res.error) {
        q.error = res.error.message || "无法读取对外接待队列";
      } else {
        const d = res.data || {};
        q.managedRoles = Array.isArray(d.managed_public_roles) ? d.managed_public_roles : [];
        q.threads = Array.isArray(d.threads) ? d.threads : [];
        if (!q.selectedThreadId || !q.threads.some((t) => t.thread_id === q.selectedThreadId)) {
          const waiting = q.threads.find((t) => t.status === "WAITING_STAFF");
          q.selectedThreadId = waiting ? waiting.thread_id : q.threads[0] ? q.threads[0].thread_id : "";
        }
      }
    } catch (err) {
      q.loading = false;
      q.error = err && err.message || "无法读取对外接待队列";
    }
    render();
  };
  const toggleStaffQueue = () => {
    const q = ensureQueue();
    q.open = !q.open;
    if (q.open) {
      state._bindingsOpen = false;
      state._societyOpen = false;
      ensureChat().open = false;
      loadStaffQueue();
    } else {
      render();
    }
  };
  const setHandlerMode = async (publicRole, handlerMode) => {
    if (!state.activeSessionId || !bridge || typeof bridge.callServerTool !== "function")
      return;
    const q = ensureQueue();
    if (q.togglingMode)
      return;
    q.togglingMode = true;
    q.error = "";
    q.loading = true;
    render();
    try {
      const res = extractToolPayload(await bridge.callServerTool({
        name: "world_ops",
        arguments: {
          session_id: state.activeSessionId,
          op: "counter_set_mode",
          public_role: publicRole,
          handler_mode: handlerMode,
          ui_initiated: true
        }
      }));
      q.togglingMode = false;
      if (res.error) {
        q.loading = false;
        q.error = res.error.message || "切换接待模式未通过";
        render();
        return;
      }
      await loadStaffQueue();
    } catch (err) {
      q.togglingMode = false;
      q.loading = false;
      q.error = err && err.message || "切换接待模式未通过";
      render();
    }
  };
  const replyAsStaff = async (threadId, rawText) => {
    if (!state.activeSessionId || !bridge || typeof bridge.callServerTool !== "function")
      return;
    const q = ensureQueue();
    if (q.sending)
      return;
    const text = String(rawText !== undefined ? rawText : q.replyDrafts[threadId] || "").trim();
    if (!text)
      return;
    q.sending = true;
    q.error = "";
    q.replyDrafts[threadId] = "";
    render();
    try {
      const res = extractToolPayload(await bridge.callServerTool({
        name: "world_ops",
        arguments: {
          session_id: state.activeSessionId,
          op: "counter_reply",
          thread_id: threadId,
          message: text,
          ui_initiated: true
        }
      }));
      q.sending = false;
      if (res.error) {
        q.error = res.error.message || "回复消息未通过";
        q.replyDrafts[threadId] = text;
        render();
        return;
      }
      await loadStaffQueue();
    } catch (err) {
      q.sending = false;
      q.error = err && err.message || "回复消息未通过";
      q.replyDrafts[threadId] = text;
      render();
    }
  };
  const toggleCounterChatMode = async () => {
    if (!bridge || typeof bridge.callServerTool !== "function")
      return;
    const chat = ensureChat();
    if (chat.togglingMode || chat.loading)
      return;
    const th = chat.thread || {};
    const pr = chat.publicRole || th.public_role || "";
    if (!pr)
      return;
    const nextMode = (th.handler_mode || "human") === "ai" ? "human" : "ai";
    chat.togglingMode = true;
    chat.error = "";
    render();
    try {
      const args = {
        ui_initiated: true,
        op: "counter_set_mode",
        public_role: pr,
        handler_mode: nextMode
      };
      if (chat.worldUri)
        args.world_uri = chat.worldUri;
      else if (chat.instanceId)
        args.instance_id = chat.instanceId;
      else if (chat.sessionId)
        args.session_id = chat.sessionId;
      else if (state.activeSessionId)
        args.session_id = state.activeSessionId;
      if (th.thread_id)
        args.thread_id = th.thread_id;
      const res = extractToolPayload(await bridge.callServerTool({ name: "world_ops", arguments: args }));
      chat.togglingMode = false;
      if (res.error) {
        chat.error = res.error.message || "切换接待模式未通过";
      } else {
        const d = res.data || {};
        if (d.thread)
          chat.thread = d.thread;
        else if (chat.thread)
          chat.thread = { ...chat.thread, handler_mode: d.handler_mode || nextMode };
        if (Array.isArray(d.turns))
          chat.turns = d.turns;
      }
    } catch (err) {
      chat.togglingMode = false;
      chat.error = err && err.message || "切换接待模式未通过";
    }
    render();
  };
  return {
    ensureChat,
    ensureQueue,
    openCounterChat,
    sendCounterMessage,
    refreshCounterThread,
    toggleCounterChatMode,
    closeCounterChat,
    loadStaffQueue,
    toggleStaffQueue,
    setHandlerMode,
    replyAsStaff
  };
}
function scrollLogToBottom(log) {
  if (!log)
    return;
  const apply = () => {
    try {
      if (typeof log.scrollHeight === "number")
        log.scrollTop = log.scrollHeight;
    } catch {}
  };
  apply();
  if (typeof globalThis.requestAnimationFrame === "function") {
    globalThis.requestAnimationFrame(() => apply());
  } else if (typeof globalThis.setTimeout === "function") {
    globalThis.setTimeout(() => apply(), 0);
  }
}
function appendInlineMarkdown(el, parent, line) {
  const str = String(line ?? "");
  const re = /(\*\*[^*\n]+?\*\*|`[^`\n]+?`)/g;
  let lastIdx = 0;
  let m;
  while ((m = re.exec(str)) !== null) {
    if (m.index > lastIdx) {
      parent.appendChild(el("span", "", str.slice(lastIdx, m.index)));
    }
    const tok = m[0];
    if (tok.startsWith("**") && tok.endsWith("**")) {
      parent.appendChild(el("strong", "", tok.slice(2, -2)));
    } else if (tok.startsWith("`") && tok.endsWith("`")) {
      parent.appendChild(el("code", "oo-chat-code", tok.slice(1, -1)));
    }
    lastIdx = re.lastIndex;
  }
  if (lastIdx < str.length || lastIdx === 0) {
    parent.appendChild(el("span", "", str.slice(lastIdx)));
  }
}
function splitMdTableRow(line) {
  let s = String(line || "").trim();
  if (s.startsWith("|"))
    s = s.slice(1);
  if (s.endsWith("|"))
    s = s.slice(0, -1);
  return s.split("|").map((c) => c.trim());
}
function isMdTableSep(line) {
  const s = String(line || "").trim();
  return /^\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?$/.test(s);
}
function renderSafeChatMarkdown(el, bubble, rawText) {
  const text = String(rawText ?? "");
  if (!text)
    return;
  const lines = text.replace(/\r\n/g, `
`).split(`
`);
  let i = 0;
  while (i < lines.length) {
    const cur = lines[i];
    if (cur.includes("|") && i + 1 < lines.length && isMdTableSep(lines[i + 1]) && splitMdTableRow(cur).length >= 2) {
      const headers = splitMdTableRow(cur);
      const tblWrap = el("div", "oo-table-wrap oo-chat-table-wrap");
      const tbl = el("table", "oo-table oo-chat-table");
      const thead = el("thead", "");
      const htr = el("tr", "");
      for (const h of headers) {
        const th = el("th", "");
        appendInlineMarkdown(el, th, h);
        htr.appendChild(th);
      }
      thead.appendChild(htr);
      tbl.appendChild(thead);
      const tbody = el("tbody", "");
      i += 2;
      while (i < lines.length && lines[i].trim() && lines[i].includes("|") && !isMdTableSep(lines[i])) {
        const cells = splitMdTableRow(lines[i]);
        const tr = el("tr", "");
        for (let ci = 0;ci < headers.length; ci += 1) {
          const td = el("td", "");
          appendInlineMarkdown(el, td, cells[ci] ?? "");
          tr.appendChild(td);
        }
        tbody.appendChild(tr);
        i += 1;
      }
      tbl.appendChild(tbody);
      tblWrap.appendChild(tbl);
      bubble.appendChild(tblWrap);
      continue;
    }
    if (!cur.trim()) {
      bubble.appendChild(el("div", "oo-chat-gap"));
      i += 1;
      continue;
    }
    const lineEl = el("div", "oo-chat-line");
    appendInlineMarkdown(el, lineEl, cur);
    bubble.appendChild(lineEl);
    i += 1;
  }
}
function renderTurnList(el, turns, { perspective = "caller" } = {}) {
  const log = el("div", "oo-chat-log");
  log.setAttribute("data-oo-counter-turns", "1");
  log.setAttribute("data-oo-chat-perspective", perspective);
  if (!Array.isArray(turns) || turns.length === 0) {
    log.appendChild(el("div", "oo-chat-empty", "对话已建立，请在下方直接用自然语言说明您的需求。"));
    return log;
  }
  for (const t of turns) {
    const side = t.sender_side || "system";
    const alignCls = side === "system" ? "oo-chat-system" : perspective === "staff" ? side === "counter" ? "oo-chat-self" : "oo-chat-other" : side === "caller" ? "oo-chat-self" : "oo-chat-other";
    const row = el("div", `oo-chat-msg oo-chat-${side} ${alignCls}`);
    row.setAttribute("data-oo-chat-side", side);
    const meta = el("div", "oo-chat-meta", t.sender_display_name || (side === "caller" ? "我" : "柜台"));
    row.appendChild(meta);
    const bubble = el("div", "oo-chat-bubble");
    renderSafeChatMarkdown(el, bubble, t.text || "");
    row.appendChild(bubble);
    if (Array.isArray(t.receipts) && t.receipts.length > 0) {
      for (const r of t.receipts) {
        const rc = el("div", "oo-chat-receipt");
        rc.appendChild(el("div", "oo-chat-receipt-title", `✓ ${r.summary || r.label || r.action}`));
        if (r.details && typeof r.details === "object") {
          const kvParts = Object.entries(r.details).slice(0, 6).map(([k, v]) => {
            if (v && typeof v === "object" && typeof v.attachment_id === "string" && typeof v.filename === "string") {
              return `${k}：\uD83D\uDCCE ${v.filename}`;
            }
            return `${k}：${typeof v === "object" ? JSON.stringify(v) : String(v)}`;
          });
          if (kvParts.length > 0)
            rc.appendChild(el("div", "oo-kv", kvParts.join(" · ")));
        }
        row.appendChild(rc);
      }
    }
    log.appendChild(row);
  }
  scrollLogToBottom(log);
  return log;
}
function renderCounterChatPanel(el, state, cbs) {
  const chat = cbs.ensureChat();
  const th = chat.thread || {};
  const mode = th.handler_mode || "human";
  const mInfo = MODE_META[mode] || MODE_META.human;
  const stKey = String(th.status || "").toUpperCase();
  const stInfo = stKey ? THREAD_STATUS_ZH[stKey] || { text: th.status, cls: "oo-pill" } : null;
  const isStandalonePublicVisitor = Boolean(state.currentCard && state.currentCard.actor && state.currentCard.actor.role === "__public__");
  const canToggleMode = Boolean(state.switcherMode !== "production" && !isStandalonePublicVisitor && (chat.publicRole || th.public_role) && typeof cbs.toggleCounterChatMode === "function");
  const wrap = el("div", "oo-card-wrap oo-chat-wrap");
  wrap.setAttribute("data-oo-counter-chat", "1");
  if (th.target_world_uri || chat.worldUri) {
    wrap.setAttribute("data-oo-counter-context", th.target_world_uri || chat.worldUri);
  }
  const head = el("div", "oo-head oo-chat-head");
  head.appendChild(el("span", "oo-badge oo-badge-federated", chat.isPrivateChat ? "\uD83D\uDCAC 自然人私聊" : "\uD83D\uDCAC 对外柜台"));
  head.appendChild(el("span", "oo-title", `当前对话上下文：${chat.targetDisplayName} · ${chat.publicRoleLabel}`));
  if (canToggleMode) {
    const nextMode = mode === "ai" ? "human" : "ai";
    const modeBtn = el("button", "oo-btn oo-btn-sm" + (mode === "ai" ? "" : " oo-btn-primary"), chat.togglingMode ? "切换中..." : mode === "ai" ? "\uD83D\uDC64 切换人工接管" : "\uD83E\uDD16 切回 AI 值守");
    modeBtn.type = "button";
    modeBtn.disabled = Boolean(chat.loading || chat.togglingMode);
    modeBtn.setAttribute("data-oo-counter-mode-toggle", nextMode);
    modeBtn.addEventListener("click", () => cbs.toggleCounterChatMode());
    head.appendChild(modeBtn);
  }
  const refBtn = el("button", "oo-btn", "↻ 刷新");
  refBtn.type = "button";
  refBtn.setAttribute("data-oo-counter-refresh", "1");
  refBtn.addEventListener("click", () => cbs.refreshCounterThread());
  const closeBtn = el("button", "oo-btn", "← 返回");
  closeBtn.type = "button";
  closeBtn.setAttribute("data-oo-counter-close", "1");
  closeBtn.addEventListener("click", () => cbs.closeCounterChat());
  head.append(refBtn, closeBtn);
  wrap.appendChild(head);
  const sub = el("div", "oo-subbar oo-chat-context-bar");
  sub.appendChild(el("span", mInfo.cls, mInfo.badge));
  if (stInfo)
    sub.appendChild(el("span", stInfo.cls, stInfo.text));
  if (th.thread_id) {
    const tidTag = el("span", "oo-thread-id-tag", th.thread_id);
    tidTag.setAttribute("data-oo-chat-thread-id", th.thread_id);
    sub.appendChild(tidTag);
  }
  sub.appendChild(el("span", "oo-kv", chat.isPrivateChat ? `\uD83D\uDD12 独立私聊上下文：仅限「${chat.targetDisplayName}」个人视角` : `\uD83D\uDD12 独立柜台上下文：仅限「${chat.targetDisplayName}」对外业务`));
  wrap.appendChild(sub);
  const body = el("div", "oo-body");
  if (chat.loading) {
    body.appendChild(el("div", "oo-status-banner", "正在连接对话上下文并加载历史消息..."));
  }
  if (chat.error) {
    body.appendChild(el("div", "oo-status-banner oo-status-err", `⚠ ${chat.error}`));
  }
  body.appendChild(renderTurnList(el, chat.turns, { perspective: "caller" }));
  const compose = el("div", "oo-chat-compose");
  const inp = el("input", "oo-input oo-chat-input");
  inp.type = "text";
  inp.placeholder = chat.isPrivateChat ? `向「${chat.targetDisplayName}」发私聊消息...` : `向「${chat.targetDisplayName} · ${chat.publicRoleLabel}」发送消息...`;
  inp.value = chat.draft || "";
  inp.disabled = Boolean(chat.loading || chat.sending || th.status === "CLOSED");
  inp.setAttribute("data-oo-counter-input", "1");
  inp.addEventListener("input", () => {
    chat.draft = inp.value;
  });
  inp.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" && !ev.shiftKey && !ev.isComposing && !ev.repeat) {
      ev.preventDefault();
      if (chat.sending || chat.loading)
        return;
      sendBtn.disabled = true;
      inp.disabled = true;
      cbs.sendCounterMessage(inp.value);
    }
  });
  const sendBtn = el("button", "oo-btn oo-btn-primary", chat.sending ? "发送中..." : "发送");
  sendBtn.type = "button";
  sendBtn.disabled = Boolean(chat.loading || chat.sending || th.status === "CLOSED");
  sendBtn.setAttribute("data-oo-counter-send", "1");
  sendBtn.addEventListener("click", () => {
    if (chat.sending || chat.loading)
      return;
    sendBtn.disabled = true;
    inp.disabled = true;
    cbs.sendCounterMessage(inp.value);
  });
  compose.append(inp, sendBtn);
  body.appendChild(compose);
  wrap.appendChild(body);
  return wrap;
}
function renderPublicRoleCounterSection(el, role, sid, counterCbs) {
  const pubRoles = Array.isArray(role && role.public_roles) ? role.public_roles : [];
  if (pubRoles.length === 0)
    return null;
  const box = el("div", "oo-chat-portal-bar");
  box.appendChild(el("div", "oo-sec-title", "\uD83D\uDCAC 对外对话柜台（自然语言交互）"));
  const acts = el("div", "oo-actions oo-actions-inline");
  for (const pr of pubRoles) {
    const modeLabel = pr.handler_mode === "ai" ? "AI 接待" : "人工接待";
    const btn = el("button", "oo-btn oo-btn-primary", `\uD83D\uDCAC 联系「${pr.label || pr.name}」（${modeLabel}）`);
    btn.type = "button";
    btn.setAttribute("data-oo-portal-chat", pr.name || "");
    btn.addEventListener("click", () => counterCbs.openCounterChat({
      session_id: sid,
      target_display_name: role.world_display_name || role.name || "对外柜台",
      public_role: pr.name,
      public_role_label: pr.label || pr.name
    }));
    acts.appendChild(btn);
  }
  box.appendChild(acts);
  return box;
}
function renderStaffReceptionDrawer(el, state, cbs) {
  const q = cbs.ensureQueue();
  const wrap = el("div", "oo-card-wrap oo-staff-queue-wrap");
  wrap.setAttribute("data-oo-staff-queue", "1");
  const head = el("div", "oo-head");
  head.appendChild(el("span", "oo-badge oo-badge-role", "\uD83D\uDCAC 接待队列"));
  head.appendChild(el("span", "oo-title", "对外柜台 / 私聊接待与模式切换"));
  const refBtn = el("button", "oo-btn", "↻ 刷新");
  refBtn.type = "button";
  refBtn.addEventListener("click", () => cbs.loadStaffQueue());
  const closeBtn = el("button", "oo-btn", "收起");
  closeBtn.type = "button";
  closeBtn.setAttribute("data-oo-staff-queue-close", "1");
  closeBtn.addEventListener("click", () => cbs.toggleStaffQueue());
  head.append(refBtn, closeBtn);
  wrap.appendChild(head);
  const body = el("div", "oo-body");
  if (q.loading)
    body.appendChild(el("div", "oo-status-banner", "正在加载对外接待会话..."));
  if (q.error)
    body.appendChild(el("div", "oo-status-banner oo-status-err", `⚠ ${q.error}`));
  if (q.managedRoles.length > 0) {
    const modeRow = el("div", "oo-staff-modes");
    for (const mr of q.managedRoles) {
      const isAi = mr.handler_mode === "ai";
      const pill = el("div", "oo-staff-mode-item");
      pill.appendChild(el("strong", "", `${mr.label || mr.name}`));
      pill.appendChild(el("span", isAi ? "oo-pill oo-pill-info" : "oo-pill oo-pill-warn", isAi ? "\uD83E\uDD16 AI 自动接待" : "\uD83D\uDC64 人工接待"));
      const nextMode = isAi ? "human" : "ai";
      const swBtn = el("button", "oo-btn", isAi ? "切换为人工接管" : "切换为 AI 自动接待");
      swBtn.type = "button";
      swBtn.setAttribute("data-oo-counter-mode-toggle", mr.name || "");
      swBtn.setAttribute("data-oo-counter-next-mode", nextMode);
      swBtn.addEventListener("click", () => cbs.setHandlerMode(mr.name, nextMode));
      pill.appendChild(swBtn);
      modeRow.appendChild(pill);
    }
    body.appendChild(modeRow);
  }
  if (q.threads.length === 0) {
    body.appendChild(el("div", "oo-kv", "当前暂无对外访客或朋友发来的对话会话。"));
  } else {
    const list = el("div", "oo-staff-thread-list");
    list.setAttribute("data-oo-staff-threads", "1");
    for (const th of q.threads) {
      const card = el("div", "oo-soc-item oo-staff-thread-card");
      card.setAttribute("data-oo-staff-thread", th.thread_id || "");
      const top = el("div", "oo-soc-item-top");
      top.appendChild(el("span", "oo-soc-item-name", `\uD83D\uDC64 ${th.caller_display_name || th.caller_world_uri}`));
      const st = THREAD_STATUS_ZH[th.status] || { text: th.status, cls: "oo-pill" };
      top.appendChild(el("span", st.cls, st.text));
      top.appendChild(el("span", "oo-kv", th.public_role_label || th.public_role || ""));
      card.appendChild(top);
      card.appendChild(renderTurnList(el, th.turns || [], { perspective: "staff" }));
      if (th.status !== "CLOSED") {
        const comp = el("div", "oo-chat-compose");
        const rInp = el("input", "oo-input oo-chat-input");
        rInp.type = "text";
        rInp.placeholder = `回复「${th.caller_display_name || "访客"}」...`;
        rInp.value = q.replyDrafts[th.thread_id] || "";
        rInp.setAttribute("data-oo-staff-reply-input", th.thread_id || "");
        rInp.addEventListener("input", () => {
          q.replyDrafts[th.thread_id] = rInp.value;
        });
        rInp.addEventListener("keydown", (ev) => {
          if (ev.key === "Enter" && !ev.shiftKey && !ev.isComposing && !ev.repeat) {
            ev.preventDefault();
            if (q.sending)
              return;
            rBtn.disabled = true;
            rInp.disabled = true;
            cbs.replyAsStaff(th.thread_id, rInp.value);
          }
        });
        const rBtn = el("button", "oo-btn oo-btn-primary", q.sending ? "发送中..." : "回复");
        rBtn.type = "button";
        rBtn.disabled = Boolean(q.sending);
        rBtn.setAttribute("data-oo-staff-reply-send", th.thread_id || "");
        rBtn.addEventListener("click", () => {
          if (q.sending)
            return;
          rBtn.disabled = true;
          rInp.disabled = true;
          cbs.replyAsStaff(th.thread_id, rInp.value);
        });
        comp.append(rInp, rBtn);
        card.appendChild(comp);
      }
      list.appendChild(card);
    }
    body.appendChild(list);
  }
  wrap.appendChild(body);
  return wrap;
}

// ../antigravity-openontology/ui/src/formatters.js
var CARD_SCHEMA = "oo.card/v1";
var CARD_TYPE_LABELS = {
  role: "岗位工作台",
  entity: "业务单据",
  service: "业务办理",
  mailbox: "任务收件箱"
};
var PHASE_LABELS = {
  readonly_result: "查询结果",
  form: "信息填写",
  dry_run_preview: "确认前核对",
  committed: "已提交生效",
  rejected: "校验未通过"
};
var STATUS_LABELS2 = {
  OPEN: "待处理",
  IN_PROGRESS: "处理中",
  COMPLETED: "已完成",
  REJECTED: "已退回",
  CANCELLED: "已取消",
  open: "待处理",
  in_progress: "处理中",
  completed: "已完成",
  done: "已完成",
  rejected: "已驳回",
  cancelled: "已取消",
  DRAFT: "草稿",
  draft: "草稿",
  PENDING: "待审批",
  pending: "待处理",
  pending_approval: "待审批",
  confirmed: "已确认",
  APPROVED: "已批准",
  approved: "已批准",
  ACTIVE: "生效中",
  active: "正常",
  suspended: "已暂停",
  frozen: "已冻结",
  archived: "已归档",
  void: "已作废",
  voided: "已作废",
  closed: "已关闭",
  overdue: "已逾期",
  escalated: "超时已升级",
  SUCCEEDED: "已成功",
  FAILED: "已失败",
  DEAD_LETTER: "死信待处理",
  low: "低",
  normal: "普通",
  high: "高",
  urgent: "紧急"
};
var COMMON_ENTITY_LABELS = {
  WorkItem: "协作待办",
  WorkItemGroup: "汇合栅栏"
};
var COMMON_FIELD_LABELS = {
  org: "所属组织",
  item_id: "任务编号",
  status: "状态",
  priority: "优先级",
  name: "名称",
  created_at: "创建时间",
  updated_at: "更新时间",
  reason: "原因说明",
  resolution: "处理结论",
  description: "说明",
  note: "备注",
  notes: "备注",
  remark: "备注",
  summary: "任务摘要",
  claimed_by: "经办人",
  assignee_actor_id: "指定经办人",
  cancel_reason: "取消原因",
  lines: "明细行",
  items: "明细项"
};
var COMMON_ACTION_LABELS = {
  send_work_item: "发起内部协作"
};
function formatEntityLabel(entityName, entityLabelsMap = null) {
  if (!entityName)
    return "";
  const raw = String(entityName);
  if (entityLabelsMap && entityLabelsMap[raw] && entityLabelsMap[raw] !== raw) {
    return String(entityLabelsMap[raw]);
  }
  return COMMON_ENTITY_LABELS[raw] || raw;
}
function formatFieldLabel(fieldName, explicitLabel = "", fieldLabelsMap = null) {
  const raw = String(fieldName || "");
  if (explicitLabel && explicitLabel !== raw && /[\u4e00-\u9fff]/.test(String(explicitLabel))) {
    return String(explicitLabel);
  }
  if (fieldLabelsMap && fieldLabelsMap[raw] && fieldLabelsMap[raw] !== raw) {
    return String(fieldLabelsMap[raw]);
  }
  return COMMON_FIELD_LABELS[raw] || explicitLabel || raw;
}
function formatRoleLabel(roleName, roleLabelsMap = null) {
  if (!roleName)
    return "";
  const raw = String(roleName);
  if (raw === "__public__")
    return "公开服务台";
  if (raw === "admin")
    return "系统管理员";
  if (roleLabelsMap && roleLabelsMap[raw] && roleLabelsMap[raw] !== raw) {
    return String(roleLabelsMap[raw]);
  }
  return raw;
}
var _PILL_DANGER_VALS = new Set([
  "urgent",
  "high",
  "overdue",
  "rejected",
  "REJECTED",
  "cancelled",
  "CANCELLED",
  "escalated",
  "failed",
  "FAILED",
  "dead_letter",
  "DEAD_LETTER",
  "suspended",
  "frozen",
  "void",
  "voided"
]);
var _PILL_WARN_VALS = new Set([
  "pending",
  "PENDING",
  "pending_approval",
  "draft",
  "DRAFT",
  "requested",
  "retrying",
  "open",
  "OPEN"
]);
var _PILL_INFO_VALS = new Set([
  "in_progress",
  "IN_PROGRESS",
  "confirmed",
  "approved",
  "APPROVED",
  "processing"
]);
var _PILL_OK_VALS = new Set([
  "completed",
  "COMPLETED",
  "done",
  "active",
  "ACTIVE",
  "closed",
  "succeeded",
  "SUCCEEDED"
]);
function semanticPillClass(fieldName, rawVal) {
  if (fieldName !== "status" && fieldName !== "priority")
    return "";
  const s = String(rawVal ?? "").trim();
  if (!s)
    return "";
  if (_PILL_DANGER_VALS.has(s) || _PILL_DANGER_VALS.has(s.toLowerCase()))
    return "oo-pill oo-pill-danger";
  if (_PILL_WARN_VALS.has(s) || _PILL_WARN_VALS.has(s.toLowerCase()))
    return "oo-pill oo-pill-warn";
  if (_PILL_INFO_VALS.has(s) || _PILL_INFO_VALS.has(s.toLowerCase()))
    return "oo-pill oo-pill-info";
  if (_PILL_OK_VALS.has(s) || _PILL_OK_VALS.has(s.toLowerCase()))
    return "oo-pill oo-pill-ok";
  return "oo-pill oo-pill-muted";
}
function _extractNumericAmount2(v) {
  if (typeof v === "number" && Number.isFinite(v))
    return v;
  if (v && typeof v === "object" && typeof v.amount === "number" && Number.isFinite(v.amount))
    return v.amount;
  return null;
}
function filterRedundantAliasColumns(cols, rows) {
  if (!Array.isArray(cols) || cols.length < 2 || !Array.isArray(rows) || rows.length === 0)
    return cols;
  const hasAmountTotal = cols.some((c) => c.name === "amount_total");
  if (!hasAmountTotal)
    return cols;
  return cols.filter((c) => {
    if (c.name !== "price")
      return true;
    const identical = rows.every((r) => {
      const a = _extractNumericAmount2(r.price);
      const b = _extractNumericAmount2(r.amount_total);
      return a !== null && b !== null && Math.abs(a - b) < 0.000001;
    });
    return !identical;
  });
}
var DIFF_OP_LABELS = {
  CREATE: "新增",
  UPDATE: "修改",
  DELETE: "删除"
};
var WORKITEM_METHOD_LABELS = {
  start: "开始处理",
  release: "释放待办",
  complete: "标记完成",
  reject: "驳回待办",
  cancel: "取消待办"
};
var GENERIC_METHOD_LABELS = {
  confirm: "确认",
  cancel: "取消",
  approve: "审批通过",
  reject: "驳回",
  close: "关闭",
  void: "作废",
  start: "开始",
  complete: "完成"
};
var ENUM_VALUE_FIELDS = new Set([
  "status",
  "priority",
  "org",
  "decision"
]);
var LONG_TEXT_FIELD_RE = /(description|note|notes|remark|reason|resolution|summary|comment|detail|content)/i;
function formatActorRole(role) {
  if (!role)
    return "";
  return role === "__public__" ? "公开服务台" : String(role);
}
function formatStatus(status, customLabels = null) {
  if (!status)
    return "";
  const s = String(status);
  if (customLabels && typeof customLabels === "object") {
    if (customLabels[s])
      return String(customLabels[s]);
    if (customLabels[s.toLowerCase()])
      return String(customLabels[s.toLowerCase()]);
  }
  return STATUS_LABELS2[s] || STATUS_LABELS2[s.toLowerCase()] || s;
}
function formatSubtitle(subtitle, stateLabels = null) {
  if (!subtitle)
    return "";
  const s = String(subtitle);
  return s.replace(/当前状态：([A-Za-z0-9_]+)/g, (_m, st) => `当前状态：${formatStatus(st, stateLabels)}`);
}
function formatActionLabel(name, description) {
  const rawName = String(name || "");
  const hasDot = rawName.includes(".");
  const owner = hasDot ? rawName.split(".")[0] : "";
  const method = hasDot ? rawName.split(".").pop() : rawName;
  const isWorkItemOwner = owner === "WorkItem" || /WorkOrder$|ApprovalCard$/.test(owner);
  const desc = String(description || "").trim();
  if (desc && /[\u4e00-\u9fff]/.test(desc)) {
    let head = desc.split(/[：:。，,；;\n]/)[0].trim();
    head = head.replace(/[（(][^）)]*[）)]?/g, "").trim();
    if (head && head.length <= 24)
      return head;
    if (head)
      return head.slice(0, 23) + "…";
  }
  if (COMMON_ACTION_LABELS[rawName])
    return COMMON_ACTION_LABELS[rawName];
  if (COMMON_ACTION_LABELS[method])
    return COMMON_ACTION_LABELS[method];
  if (isWorkItemOwner && WORKITEM_METHOD_LABELS[method])
    return WORKITEM_METHOD_LABELS[method];
  if (GENERIC_METHOD_LABELS[method])
    return GENERIC_METHOD_LABELS[method];
  return rawName;
}
var CURRENCY_SYMBOLS = { CNY: "¥", RMB: "¥", USD: "$", EUR: "€", HKD: "HK$", GBP: "£", JPY: "¥" };
var ISO_TS_RE = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})(?::\d{2}(?:\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?$/;
var DECIMAL_STR_RE = /^-?(?:0|[1-9]\d*)(?:\.\d+)?$/;
var MONEY_FIELD_RE = /(?:amount|price|credit|balance|limit|fee|cost|paid|allocated|subtotal|revenue|tariff|refund|budget|debit|quota|cap|committed|spent|remaining|available|payable|receivable|total_amount|total_price|total_value|tax_amount|net_amount|gross_amount)/i;
var COUNT_FIELD_RE = /(?:qty|quantity|count|seats|calls|days|weight|hours|attempts|retries|lines|bonds)/i;
var YEAR_FIELD_RE = /^(?:year|fiscal_year|tax_year|budget_year|年份|年度|财年|会计年度|所属年度)$|_year$/i;
var RATE_FIELD_RE = /(?:^rate$|_rate$|^ratio$|税率|比率|利率|折扣率)/i;
var CODE_OR_ID_FIELD_RE = /(?:^id$|_id$|^code$|_code$|^no$|_no$|account|phone|mobile|iban|card|zip|postal)/i;
function resolveCurrencySymbol(code) {
  const k = String(code || "").trim().toUpperCase();
  if (!k)
    return "¥";
  return CURRENCY_SYMBOLS[k] || `${k} `;
}
function formatDecimalString(rawStr, forceDecimals = false) {
  const s = String(rawStr ?? "").trim();
  if (!DECIMAL_STR_RE.test(s))
    return s;
  const neg = s.startsWith("-");
  const body = neg ? s.slice(1) : s;
  const dotIdx = body.indexOf(".");
  const intPart = dotIdx >= 0 ? body.slice(0, dotIdx) : body;
  let decPart = dotIdx >= 0 ? body.slice(dotIdx + 1) : "";
  if (forceDecimals) {
    if (decPart.length === 0)
      decPart = "00";
    else if (decPart.length === 1)
      decPart = `${decPart}0`;
  }
  const withCommas = intPart.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  const signed = neg ? `-${withCommas}` : withCommas;
  return decPart.length > 0 ? `${signed}.${decPart}` : signed;
}
function formatNumberWithCommas(num, forceDecimals = false) {
  if (!Number.isFinite(num))
    return String(num);
  const fixed = forceDecimals || !Number.isInteger(num) ? num.toFixed(2) : String(num);
  return formatDecimalString(fixed, forceDecimals);
}
function formatIsoTimestampLocal(trimmed) {
  const m = ISO_TS_RE.exec(trimmed);
  if (!m)
    return null;
  const tz = m[3];
  if (tz) {
    const dt = new Date(trimmed);
    if (!Number.isNaN(dt.getTime())) {
      const pad = (n) => String(n).padStart(2, "0");
      return `${dt.getFullYear()}-${pad(dt.getMonth() + 1)}-${pad(dt.getDate())} ${pad(dt.getHours())}:${pad(dt.getMinutes())}`;
    }
  }
  return `${m[1]} ${m[2]}`;
}
function _parseScaledDecimal(raw, scale = 4) {
  const s = String(raw ?? "").trim();
  if (!DECIMAL_STR_RE.test(s))
    return null;
  const neg = s.startsWith("-");
  const body = neg ? s.slice(1) : s;
  const [intP, decP = ""] = body.split(".");
  const padded = (decP + "0".repeat(scale)).slice(0, scale);
  const big = BigInt(intP) * BigInt(10 ** scale) + BigInt(padded);
  return neg ? -big : big;
}
function _formatScaledDecimal(bigVal, scale = 4) {
  const neg = bigVal < 0n;
  const abs = neg ? -bigVal : bigVal;
  const roundFactor = BigInt(10 ** Math.max(0, scale - 2));
  const cents = (abs + roundFactor / 2n) / roundFactor;
  const cInt = cents / 100n;
  const cFrac = String(cents % 100n).padStart(2, "0");
  const str = `${neg ? "-" : ""}${cInt}.${cFrac}`;
  return formatDecimalString(str, true);
}
function formatValue(val, fieldName = "", fieldLabel = "") {
  if (val === null || val === undefined)
    return "—";
  if (val === "")
    return "—";
  if (typeof val === "boolean")
    return val ? "是" : "否";
  const fnStr = String(fieldName || "");
  const flStr = String(fieldLabel || "");
  const isMoneyField = MONEY_FIELD_RE.test(fnStr) && !COUNT_FIELD_RE.test(fnStr) && !RATE_FIELD_RE.test(fnStr);
  const isYearField = !isMoneyField && (YEAR_FIELD_RE.test(fnStr.trim()) || YEAR_FIELD_RE.test(flStr.trim()));
  if (typeof val === "number") {
    if (isMoneyField)
      return formatNumberWithCommas(val, true);
    if (isYearField)
      return String(val);
    if (Math.abs(val) >= 1000)
      return formatNumberWithCommas(val, false);
    return String(val);
  }
  if (typeof val === "string") {
    const trimmed = val.trim();
    const tsFmt = formatIsoTimestampLocal(trimmed);
    if (tsFmt)
      return tsFmt;
    if (DECIMAL_STR_RE.test(trimmed) && !CODE_OR_ID_FIELD_RE.test(fnStr)) {
      if (isMoneyField)
        return formatDecimalString(trimmed, true);
      if (isYearField)
        return trimmed;
      if (trimmed.includes(".")) {
        return RATE_FIELD_RE.test(fnStr) ? trimmed : formatDecimalString(trimmed, true);
      }
    }
    return val;
  }
  if (typeof val === "object" && !Array.isArray(val)) {
    if (typeof val.attachment_id === "string" && val.attachment_id && typeof val.filename === "string") {
      return `\uD83D\uDCCE ${val.filename}`;
    }
    if ((typeof val.amount === "number" || typeof val.amount === "string") && typeof val.currency === "string") {
      const sym = resolveCurrencySymbol(val.currency);
      const amtFmt = typeof val.amount === "string" ? formatDecimalString(val.amount, true) : formatNumberWithCommas(val.amount, true);
      return `${sym}${amtFmt}`;
    }
    if (Object.keys(val).length === 0)
      return "—";
    try {
      return JSON.stringify(val);
    } catch {
      return String(val);
    }
  }
  if (Array.isArray(val)) {
    if (val.length === 0)
      return "—";
    if (val.every((x) => x && typeof x === "object" && !Array.isArray(x))) {
      const summaries = val.map((item, idx) => {
        const parts = Object.entries(item).filter(([, v]) => v !== null && v !== undefined && v !== "").slice(0, 4).map(([k, v]) => formatValue(v, k));
        return `#${idx + 1} ${parts.join(" · ")}`;
      });
      return `${val.length} 条明细：${summaries.join("；")}`;
    }
    try {
      return JSON.stringify(val);
    } catch {
      return String(val);
    }
  }
  return String(val);
}
function isHiddenNoiseField(name, val) {
  if (name === "rls_scope" || name === "_entity_type")
    return true;
  if (name === "result_payload" && (val === null || val === undefined || val === "" || typeof val === "object" && Object.keys(val).length === 0)) {
    return true;
  }
  if (name === "payload" && (val === null || val === undefined || val === "" || typeof val === "object")) {
    return true;
  }
  return false;
}
function orderedParamEntries(params, inputSchema) {
  const entries = [];
  const seen = new Set;
  const props = inputSchema && inputSchema.properties && typeof inputSchema.properties === "object" ? Object.keys(inputSchema.properties) : [];
  for (const k of props) {
    if (Object.prototype.hasOwnProperty.call(params, k)) {
      entries.push([k, params[k]]);
      seen.add(k);
    }
  }
  for (const [k, v] of Object.entries(params || {})) {
    if (!seen.has(k))
      entries.push([k, v]);
  }
  return entries;
}
function resolveArrayItemObjectSchema(propSchema, rootSchema) {
  if (!propSchema || typeof propSchema !== "object")
    return null;
  let arrSchema = propSchema;
  if (arrSchema.type !== "array" && Array.isArray(arrSchema.anyOf)) {
    const found = arrSchema.anyOf.find((s) => s && s.type === "array");
    if (found)
      arrSchema = found;
  }
  if (arrSchema.type !== "array" || !arrSchema.items || typeof arrSchema.items !== "object")
    return null;
  let itemSchema = arrSchema.items;
  if (typeof itemSchema.$ref === "string") {
    const refName = itemSchema.$ref.split("/").pop();
    const defs = rootSchema && (rootSchema.$defs || rootSchema.definitions) || {};
    if (refName && defs[refName] && typeof defs[refName] === "object") {
      itemSchema = defs[refName];
    }
  }
  if (itemSchema && itemSchema.properties && typeof itemSchema.properties === "object" && Object.keys(itemSchema.properties).length > 0) {
    return itemSchema;
  }
  return null;
}
function resolvePropType(propSchema) {
  if (!propSchema || typeof propSchema !== "object")
    return "string";
  if (Array.isArray(propSchema["x-oo-options"]) && propSchema["x-oo-options"].length > 0)
    return "ref_select";
  if (Array.isArray(propSchema.enum) && propSchema.enum.length > 0)
    return "enum";
  if (propSchema.format === "decimal")
    return "decimal";
  if (propSchema.type)
    return String(propSchema.type);
  if (Array.isArray(propSchema.anyOf)) {
    const hasNum = propSchema.anyOf.some((s) => s && s.type === "number");
    const hasPatternStr = propSchema.anyOf.some((s) => s && s.type === "string" && typeof s.pattern === "string");
    if (hasNum && hasPatternStr)
      return "decimal";
    const nonNull = propSchema.anyOf.find((s) => s && s.type && s.type !== "null");
    if (nonNull)
      return String(nonNull.type);
  }
  return "string";
}
function inferSchemaFromParams(params) {
  const props = {};
  const req = [];
  if (!params || typeof params !== "object") {
    return { type: "object", properties: props, required: req };
  }
  for (const [k, v] of Object.entries(params)) {
    let tp = "string";
    if (typeof v === "boolean")
      tp = "boolean";
    else if (typeof v === "number")
      tp = Number.isInteger(v) ? "integer" : "number";
    else if (v && typeof v === "object")
      tp = Array.isArray(v) ? "array" : "object";
    props[k] = { type: tp, title: k };
    req.push(k);
  }
  return { type: "object", properties: props, required: req };
}
function extractToolPayload(toolResult) {
  if (!toolResult || typeof toolResult !== "object") {
    return { ok: false, card: null, sessions: null, data: null, error: null };
  }
  let raw = toolResult.structuredContent;
  if (!raw && Array.isArray(toolResult.content)) {
    const txtBlock = toolResult.content.find((c) => c && c.type === "text" && typeof c.text === "string");
    if (txtBlock) {
      try {
        raw = JSON.parse(txtBlock.text);
      } catch {
        raw = null;
      }
    }
  }
  if (!raw || typeof raw !== "object") {
    return { ok: !toolResult.isError, card: null, sessions: null, data: null, error: null };
  }
  const data = raw.data && typeof raw.data === "object" ? raw.data : raw;
  let card = null;
  if (raw.card && raw.card.schema === CARD_SCHEMA) {
    card = raw.card;
  } else if (data.card && data.card.schema === CARD_SCHEMA) {
    card = data.card;
  } else if (raw.schema === CARD_SCHEMA) {
    card = raw;
  }
  const sessions = Array.isArray(data.sessions) ? data.sessions : null;
  const error = raw.ok === false ? { code: raw.error || "ERROR", message: raw.message || "操作失败" } : null;
  return {
    ok: raw.ok !== false && !toolResult.isError,
    card,
    sessions,
    data,
    error
  };
}
function buildSyncMessage(card) {
  const actor = card.actor || {};
  const p = card.payload || {};
  const rLabels = p.role_labels && typeof p.role_labels === "object" ? p.role_labels : {};
  const roleDisplay = p.role && p.role.display_name || formatRoleLabel(actor.role, rLabels) || "当前岗位";
  const ontoDisplay = card.ontology_label || p.ontology_label || card.ontology || "当前业务";
  const scope = `${ontoDisplay} · ${roleDisplay}`;
  const phase = p.phase || "";
  const targetName = p.target && p.target.name ? formatActionLabel(p.target.name, p.target.description || "") : card.title || "当前操作";
  if (p.error || phase === "rejected") {
    const code = p.error && p.error.code || "RULE_REJECTED";
    const msg = p.error && p.error.message || "触发业务规则拦截";
    return `我在卡片中执行「${targetName}」时被业务规则拦截：[${code}] ${msg}（${scope}），请帮我分析原因并告诉我下一步该怎么处理。`;
  }
  if (phase === "dry_run_preview") {
    return `我已在卡片中完成「${targetName}」的沙盘试算预览（${scope}），请结合试算结果继续。`;
  }
  if (phase === "committed") {
    const ret = p.return_value !== null && p.return_value !== undefined ? `，返回：${formatValue(p.return_value)}` : "";
    return `我已在卡片中提交「${targetName}」并生效${ret}（${scope}），请结合最新业务状态继续。`;
  }
  if (phase === "readonly_result") {
    return `我已在卡片中完成「${targetName}」查询（${scope}），请结合查询结果继续。`;
  }
  return `我当前在卡片中查看「${card.title || "业务卡片"}」（${scope}），请结合最新业务状态继续。`;
}
function splitServiceTarget(targetName) {
  const s = String(targetName || "");
  const dot = s.indexOf(".");
  if (dot > 0 && dot < s.length - 1) {
    return { service: s.slice(0, dot), operation: s.slice(dot + 1) };
  }
  return { service: s, operation: s };
}
var ENTITY_KIND_ORDER = { document: 0, ledger: 1, master: 2 };
var ENTITY_KIND_GROUP_LABELS = {
  document: "\uD83D\uDCC4 业务单据",
  ledger: "\uD83D\uDCCA 台账余额",
  master: "\uD83D\uDDC2 基础档案",
  other: "\uD83D\uDCCB 协作待办与其他"
};
function entityKindIcon(kind) {
  if (kind === "document")
    return "\uD83D\uDCC4";
  if (kind === "ledger")
    return "\uD83D\uDCCA";
  if (kind === "master")
    return "\uD83D\uDDC2";
  return "\uD83D\uDCCB";
}
function groupEntitiesForRoleNav(entities, entityKinds, entityModules, moduleLabels, entityCounts) {
  const kinds = entityKinds && typeof entityKinds === "object" ? entityKinds : {};
  const mods = entityModules && typeof entityModules === "object" ? entityModules : {};
  const modLabels = moduleLabels && typeof moduleLabels === "object" ? moduleLabels : {};
  const counts = entityCounts && typeof entityCounts === "object" ? entityCounts : {};
  const sortList = (list) => [...list].sort((a, b) => {
    const aWi = a === "WorkItem" ? 1 : 0;
    const bWi = b === "WorkItem" ? 1 : 0;
    if (aWi !== bWi)
      return aWi - bWi;
    const ka = kinds[a] in ENTITY_KIND_ORDER ? ENTITY_KIND_ORDER[kinds[a]] : 3;
    const kb = kinds[b] in ENTITY_KIND_ORDER ? ENTITY_KIND_ORDER[kinds[b]] : 3;
    if (ka !== kb)
      return ka - kb;
    const ca = typeof counts[a] === "number" ? counts[a] : -1;
    const cb = typeof counts[b] === "number" ? counts[b] : -1;
    if (ca !== cb)
      return cb - ca;
    return a.localeCompare(b);
  });
  const sorted = sortList(entities);
  const distinctMods = [...new Set(sorted.map((e) => mods[e]).filter(Boolean))];
  if (distinctMods.length >= 2 && sorted.length > 6) {
    const groups = [];
    const byMod = new Map;
    const unassigned = [];
    for (const e of sorted) {
      const m = mods[e];
      if (m) {
        if (!byMod.has(m))
          byMod.set(m, []);
        byMod.get(m).push(e);
      } else {
        unassigned.push(e);
      }
    }
    const modOrder = [];
    for (const e of entities) {
      const m = mods[e];
      if (m && byMod.has(m) && !modOrder.includes(m))
        modOrder.push(m);
    }
    for (const m of Object.keys(modLabels)) {
      if (byMod.has(m) && !modOrder.includes(m))
        modOrder.push(m);
    }
    for (const m of byMod.keys()) {
      if (!modOrder.includes(m))
        modOrder.push(m);
    }
    for (let idx = 0;idx < modOrder.length; idx += 1) {
      const m = modOrder[idx];
      const items = sortList(byMod.get(m));
      const allMaster = items.every((e) => kinds[e] === "master");
      groups.push({
        key: `mod:${m}`,
        label: `\uD83D\uDCE6 ${modLabels[m] || m}`,
        items,
        defaultCollapsed: allMaster && modOrder.length >= 3
      });
    }
    if (unassigned.length > 0) {
      groups.push({
        key: "mod:__other__",
        label: "\uD83D\uDCCB 通用与协作",
        items: sortList(unassigned),
        defaultCollapsed: true
      });
    }
    return { grouped: true, groups, flat: sorted };
  }
  const distinctKinds = [...new Set(sorted.map((e) => kinds[e] || "other"))];
  if (distinctKinds.length >= 2 && sorted.length > 8) {
    const groups = [];
    for (const k of ["document", "ledger", "master", "other"]) {
      const items = sorted.filter((e) => (kinds[e] || "other") === k);
      if (items.length > 0) {
        groups.push({
          key: `kind:${k}`,
          label: ENTITY_KIND_GROUP_LABELS[k] || ENTITY_KIND_GROUP_LABELS.other,
          items,
          defaultCollapsed: k === "master" || k === "other"
        });
      }
    }
    return { grouped: true, groups, flat: sorted };
  }
  return { grouped: false, groups: [], flat: sorted };
}

// ../antigravity-openontology/ui/src/workbench_dashboard.js
function resolveOutboxStatusPill(ob, isSandboxCommitted = false) {
  if (!ob || typeof ob !== "object")
    return null;
  const rawSt = String(ob.outbox_status || ob.status || ob.outbox_result && ob.outbox_result.status || "").toUpperCase();
  const isSandboxOb = Boolean(isSandboxCommitted || rawSt === "SANDBOX_INTERCEPTED" || ob.outbox_result && (ob.outbox_result.sandbox_intercepted || ob.outbox_result.intercepted));
  if (isSandboxOb)
    return { cls: "oo-pill oo-pill-warn", text: "沙盘已熔断" };
  if (ob.outbox_result && typeof ob.outbox_result === "object") {
    const isRejOb = Boolean(ob.outbox_result.rejected || String(ob.outbox_result.outcome || "").startsWith("rejected"));
    return {
      cls: isRejOb ? "oo-pill oo-pill-err" : "oo-pill oo-pill-ok",
      text: isRejOb ? "对端拒收已处理" : "已同步完成"
    };
  }
  return null;
}
function clearStaleReadonlyResult(state, err = null, submittedParams = null) {
  if (!state || !state.currentCard || state.currentCard.card_type !== "service")
    return false;
  const p = state.currentCard.payload || {};
  if (p.phase !== "readonly_result" && !(p.target && p.target.readonly))
    return false;
  const nextPayload = {
    ...p,
    return_value: null,
    diffs: [],
    ...submittedParams && typeof submittedParams === "object" ? { params: { ...submittedParams } } : {},
    ...err ? {
      phase: "rejected",
      error: {
        code: String(err.code || "QUERY_FAILED"),
        message: String(err.message || err)
      }
    } : {}
  };
  state.currentCard = {
    ...state.currentCard,
    ...err ? { subtitle: "查询校验未通过，请修正参数后重试" } : {},
    payload: nextPayload
  };
  return true;
}
function attachTableScrollCue(el, wrapEl) {
  if (!wrapEl || typeof requestAnimationFrame !== "function")
    return;
  const syncCue = () => {
    if (!wrapEl.isConnected || !wrapEl.parentNode)
      return;
    const prev = wrapEl.previousElementSibling;
    const existing = prev && prev.classList && prev.classList.contains("oo-table-scroll-cue") ? prev : null;
    const needsCue = wrapEl.scrollWidth > wrapEl.clientWidth + 6;
    if (needsCue && !existing) {
      const cue = el("div", "oo-table-scroll-cue", "↔ 表格列较多，可左右滑动查看全部字段与操作");
      wrapEl.parentNode.insertBefore(cue, wrapEl);
    } else if (!needsCue && existing) {
      existing.remove();
    }
  };
  requestAnimationFrame(syncCue);
  if (typeof ResizeObserver === "function") {
    const ro = new ResizeObserver(() => syncCue());
    ro.observe(wrapEl);
  }
}
function ingestRoleDashboardMeta(state, parsed) {
  if (!parsed || !parsed.data || !parsed.data.role_dashboard_meta)
    return;
  const rm = parsed.data.role_dashboard_meta;
  const sid = parsed.card && parsed.card.session_id || parsed.data.active_session_id || state.activeSessionId;
  if (!sid || !rm || !rm.dashboard)
    return;
  if (!state._dashboardBySession)
    state._dashboardBySession = {};
  state._dashboardBySession[sid] = {
    dashboard: rm.dashboard,
    worldDisplayName: rm.dashboard.world_display_name || "",
    sops: Array.isArray(rm.sops) ? rm.sops : [],
    managedPublicRoles: Array.isArray(rm.managed_public_roles) ? rm.managed_public_roles : [],
    institutionalMemory: rm.institutional_memory && typeof rm.institutional_memory === "object" ? rm.institutional_memory : null
  };
}
function syncDashboardCache(state, isPublicActive) {
  if (state.currentCard && state.currentCard.card_type === "role" && !isPublicActive && state.currentCard.payload && state.currentCard.payload.dashboard) {
    if (!state._dashboardBySession)
      state._dashboardBySession = {};
    const cSid = state.currentCard.session_id || state.activeSessionId;
    const sops = Array.isArray(state.currentCard.payload.role && state.currentCard.payload.role.sops) ? state.currentCard.payload.role.sops : [];
    const managedPublicRoles = Array.isArray(state.currentCard.payload.role && state.currentCard.payload.role.managed_public_roles) ? state.currentCard.payload.role.managed_public_roles : [];
    const institutionalMemory = state.currentCard.payload.role && state.currentCard.payload.role.institutional_memory && typeof state.currentCard.payload.role.institutional_memory === "object" ? state.currentCard.payload.role.institutional_memory : null;
    const roleTitle = String(state.currentCard.payload && state.currentCard.payload.role && state.currentCard.payload.role.display_name || state.currentCard.title || "").replace(/\s*·\s*上岗工作台$/, "");
    if (cSid) {
      state._dashboardBySession[cSid] = {
        dashboard: state.currentCard.payload.dashboard,
        worldDisplayName: state.currentCard.payload.dashboard.world_display_name || "",
        roleDisplayName: roleTitle,
        sops,
        managedPublicRoles,
        institutionalMemory
      };
    }
    state._activeRoleSops = sops;
    state._activeRoleMemory = institutionalMemory;
  }
  const activeSid = state.currentCard && state.currentCard.session_id || state.activeSessionId;
  const entry = !isPublicActive && activeSid && state._dashboardBySession ? state._dashboardBySession[activeSid] : null;
  if (entry) {
    state._activeRoleSops = entry.sops || [];
    state._activeRoleMemory = entry.institutionalMemory || null;
  } else if (isPublicActive && state.currentCard && state.currentCard.payload && state.currentCard.payload.role) {
    state._activeRoleMemory = state.currentCard.payload.role.institutional_memory || null;
  }
  return { activeSid, entry };
}
function mountSituationLayout(el, state, { activeSid, dashEntry, cardEl, invokeServerTool, render }) {
  if (!dashEntry || !dashEntry.dashboard || !state.currentCard || state.currentCard.card_type === "mailbox") {
    return cardEl;
  }
  const wbLayout = el("div", "oo-wb-layout");
  wbLayout.setAttribute("data-oo-wb-layout", "1");
  const curView = state.currentCard.card_type === "role" ? state._wbSubView === "inbox" ? "inbox" : "home" : state.currentCard.card_type === "entity" ? "entity" : "other";
  const curEnt = state.currentCard.card_type === "entity" ? state.currentCard.payload && state.currentCard.payload.entity_type : "";
  let liveInboxCount = Number(dashEntry.dashboard.inbox_count || 0);
  if (state.currentCard.card_type === "role" && Array.isArray(state.currentCard.payload && state.currentCard.payload.replies) && state.dismissedReplies && state.dismissedReplies.size > 0) {
    const dismissedNow = state.currentCard.payload.replies.filter((r) => r && r.item_id && state.dismissedReplies.has(r.item_id)).length;
    liveInboxCount = Math.max(0, liveInboxCount - dismissedNow);
  }
  const navDash = { ...dashEntry.dashboard, inbox_count: liveInboxCount };
  wbLayout.appendChild(renderSituationSidebar(el, navDash, {
    activeView: curView,
    activeEntity: curEnt,
    onSelectHome: () => {
      state._wbSubView = "home";
      state.history = [];
      invokeServerTool("get_role_handbook", { session_id: activeSid }, "正在加载今日工作台...", { replaceTop: true });
    },
    onSelectEntity: (ename, elbl) => {
      state._wbSubView = "home";
      const curRoleCode = state.currentCard && state.currentCard.actor && state.currentCard.actor.role;
      const curRoleMap = state.currentCard && state.currentCard.payload && state.currentCard.payload.role_labels;
      const fallbackRoleTitle = dashEntry.roleDisplayName || curRoleCode && curRoleMap && curRoleMap[curRoleCode] || state.currentCard && state.currentCard.actor && state.currentCard.actor.role_label || "工作台";
      const rootHome = state.history.length > 0 && state.history[0] && state.history[0].card_type === "role" && state.history[0] || state.currentCard && state.currentCard.card_type === "role" && state.currentCard || {
        card_type: "role",
        session_id: activeSid,
        title: fallbackRoleTitle,
        _ooWriteGen: -1
      };
      state.history = [rootHome];
      invokeServerTool("query_objects", { session_id: activeSid, entity: ename, limit: 20, view_mode: "table" }, `正在加载 ${elbl}...`, { replaceTop: true });
    },
    onSelectInbox: () => {
      state._wbSubView = "inbox";
      state.history = [];
      if (state.currentCard && state.currentCard.card_type === "role")
        render();
      else
        invokeServerTool("get_role_handbook", { session_id: activeSid }, "正在加载协作待办...", { replaceTop: true });
    }
  }));
  const mainHost = el("div", "oo-wb-main");
  mainHost.setAttribute("data-oo-wb-main", "1");
  mainHost.appendChild(cardEl);
  wbLayout.appendChild(mainHost);
  return wbLayout;
}
function renderRoleRepliesSection(el, host, card, state, { renderWorkItemAction, render }) {
  const p = card.payload || {};
  const roleLabels = p.role_labels && typeof p.role_labels === "object" ? p.role_labels : {};
  const fieldLabels = p.field_labels && typeof p.field_labels === "object" ? p.field_labels : {};
  const allReplies = Array.isArray(p.replies) ? p.replies : [];
  const replies = allReplies.filter((rwi) => !state.dismissedReplies || !state.dismissedReplies.has(rwi.item_id));
  if (replies.length === 0)
    return;
  host.appendChild(el("div", "oo-sec-title", `收到协作回执（${replies.length}）`));
  for (const rwi of replies) {
    const box = el("div", "oo-item");
    const top = el("div", "oo-item-top");
    top.appendChild(el("span", "oo-badge oo-badge-role", rwi.item_id || "回执"));
    const stCls = rwi.status === "REJECTED" ? "oo-badge oo-badge-danger" : "oo-badge oo-badge-ok";
    top.appendChild(el("span", stCls, formatStatus(rwi.status || "COMPLETED")));
    const tgtLabel = rwi.to_target_label || formatRoleLabel(rwi.to_target, roleLabels);
    if (tgtLabel)
      top.appendChild(el("span", "", `回报方：${tgtLabel}`));
    if (rwi.claimed_by)
      top.appendChild(el("span", "oo-badge", `经办人：${rwi.claimed_by_label || rwi.claimed_by}`));
    box.appendChild(top);
    if (rwi.summary)
      box.appendChild(el("div", "", rwi.summary));
    const rpVals = rwi.result_payload && typeof rwi.result_payload === "object" ? Object.values(rwi.result_payload).map((v) => String(v ?? "").trim()) : [];
    const dupRes = rwi.resolution && rpVals.includes(String(rwi.resolution).trim());
    if (rwi.resolution && !dupRes)
      box.appendChild(el("div", "oo-kv", `回执结论：${rwi.resolution}`));
    if (rwi.result_payload && Object.keys(rwi.result_payload).length > 0) {
      const rfLabels = rwi.result_field_labels && typeof rwi.result_field_labels === "object" ? rwi.result_field_labels : {};
      const rpKv = el("div", "oo-kv");
      for (const [k, v] of Object.entries(rwi.result_payload)) {
        if (v === null || v === undefined || v === "")
          continue;
        const kLbl = formatFieldLabel(k, rfLabels[k] || "", fieldLabels);
        const vStr = formatValue(v, k);
        rpKv.appendChild(el("span", "oo-badge", `${kLbl}：${vStr}`));
      }
      if (rpKv.children.length > 0)
        box.appendChild(rpKv);
    }
    const bar = el("div", "oo-actions");
    if (Array.isArray(rwi.actions)) {
      for (const act of rwi.actions)
        bar.appendChild(renderWorkItemAction(act, box));
    }
    const ackBtn = el("button", "oo-btn", "✓ 已知悉");
    ackBtn.type = "button";
    ackBtn.addEventListener("click", () => {
      if (rwi.item_id && state.dismissedReplies)
        state.dismissedReplies.add(rwi.item_id);
      render();
    });
    bar.appendChild(ackBtn);
    box.appendChild(bar);
    host.appendChild(box);
  }
}
function renderRoleInboxSection(el, host, card, { renderWorkItemAction, showEmpty = true }) {
  const p = card.payload || {};
  const inbox = p.inbox || {};
  const roleLabels = p.role_labels && typeof p.role_labels === "object" ? p.role_labels : {};
  const items = Array.isArray(inbox.items) ? inbox.items : [];
  if (items.length > 0) {
    host.appendChild(el("div", "oo-sec-title", `协作待办收件箱（待处理 ${inbox.open_count ?? 0} · 处理中 ${inbox.in_progress_count ?? 0}）`));
    for (const wi of items) {
      const box = el("div", "oo-item");
      const top = el("div", "oo-item-top");
      top.appendChild(el("span", "oo-badge oo-badge-role", wi.item_id || "协作待办"));
      const stCls = wi.status === "IN_PROGRESS" ? "oo-badge oo-badge-warn" : "oo-badge";
      top.appendChild(el("span", stCls, formatStatus(wi.status || "OPEN")));
      const fromDisp = wi.from_role_label || formatRoleLabel(wi.from_role, roleLabels);
      if (fromDisp)
        top.appendChild(el("span", "", `发起方：${fromDisp}`));
      if (wi.assignee_actor_id)
        top.appendChild(el("span", "oo-badge", `指定：${wi.assignee_label || wi.assignee_actor_id}`));
      if (wi.claimed_by)
        top.appendChild(el("span", "oo-badge oo-badge-warn", `经办人：${wi.claimed_by_label || wi.claimed_by}`));
      if (wi.operation)
        top.appendChild(el("span", "oo-badge", wi.operation_label || formatStatus(wi.operation)));
      box.appendChild(top);
      if (wi.summary)
        box.appendChild(el("div", "", wi.summary));
      if (Array.isArray(wi.actions) && wi.actions.length > 0) {
        const bar = el("div", "oo-actions");
        for (const act of wi.actions)
          bar.appendChild(renderWorkItemAction(act, box, wi.result_schema || null));
        box.appendChild(bar);
      }
      host.appendChild(box);
    }
  } else if (showEmpty) {
    host.appendChild(el("div", "oo-sec-title", "协作待办收件箱"));
    host.appendChild(el("div", "oo-kv", "暂无跨岗位指派待办"));
  }
}
function dispatchInlineAction(act, sid, { invokeServerTool, executeWriteAction }) {
  if (!act || !act.action)
    return;
  const label = act.label || formatActionLabel(act.action, act.description);
  const prefill = act.prefill && typeof act.prefill === "object" ? { ...act.prefill } : {};
  const needsForm = Boolean(act.has_extra_required || act.has_editable_params);
  const reqConfirm = Boolean(act.requires_confirm);
  if (needsForm) {
    return invokeServerTool("dry_run_action", { session_id: sid, action: act.action, params: prefill, form_only: true }, `正在打开「${label}」表单...`);
  }
  if (reqConfirm) {
    return invokeServerTool("dry_run_action", { session_id: sid, action: act.action, params: prefill, form_only: false }, `正在试算「${label}」变更影响...`);
  }
  return executeWriteAction({
    sessionId: sid,
    action: act.action,
    params: prefill,
    niceLabel: label,
    directCommit: true
  });
}
function dispatchGlobalAction(op, sid, { invokeServerTool, executeWriteAction }) {
  if (!op)
    return;
  const actionName = op.name || op.action;
  const label = op.label || formatActionLabel(actionName, op.description);
  const reqConfirm = Boolean(op.requires_confirm);
  const schema = op.input_schema;
  const propCount = schema && schema.properties ? Object.keys(schema.properties).length : 0;
  const needsForm = Boolean(op.is_creation || op.has_extra_required || op.has_editable_params || propCount > 0 || op.has_extra_required === undefined && op.has_editable_params === undefined && !schema);
  if (!needsForm) {
    if (reqConfirm) {
      return invokeServerTool("dry_run_action", { session_id: sid, action: actionName, params: {}, form_only: false }, `正在试算「${label}」变更影响...`);
    }
    return executeWriteAction({
      sessionId: sid,
      action: actionName,
      params: {},
      niceLabel: label,
      directCommit: true
    });
  }
  return invokeServerTool("dry_run_action", { session_id: sid, action: actionName, params: {}, form_only: true }, `正在打开「${label}」表单...`);
}
function renderSituationSidebar(el, dashboard, { activeView, activeEntity, onSelectHome, onSelectEntity, onSelectInbox }) {
  const aside = el("aside", "oo-wb-sidebar");
  aside.setAttribute("data-oo-wb-sidebar", "1");
  const homeBtn = el("button", "oo-wb-nav-item" + (activeView === "home" ? " oo-wb-nav-active" : ""), "");
  homeBtn.type = "button";
  homeBtn.setAttribute("data-oo-wb-nav", "home");
  homeBtn.appendChild(el("span", "oo-wb-nav-label", "\uD83D\uDCCC 今日工作台"));
  if (dashboard.total_live_docs > 0) {
    homeBtn.appendChild(el("span", "oo-wb-nav-badge oo-wb-nav-badge-warn", String(dashboard.total_live_docs)));
  }
  homeBtn.addEventListener("click", () => onSelectHome && onSelectHome());
  aside.appendChild(homeBtn);
  const groups = Array.isArray(dashboard.nav_groups) ? dashboard.nav_groups : [];
  for (const grp of groups) {
    const gWrap = el("div", "oo-wb-nav-group");
    gWrap.setAttribute("data-oo-wb-nav-group", grp.key || "");
    gWrap.appendChild(el("div", "oo-wb-nav-group-title", `${grp.icon || ""} ${grp.label || ""}`.trim()));
    const items = Array.isArray(grp.items) ? grp.items : [];
    for (const it of items) {
      const isCur = activeView === "entity" && activeEntity === it.entity;
      const btn = el("button", "oo-wb-nav-item" + (isCur ? " oo-wb-nav-active" : ""), "");
      btn.type = "button";
      btn.setAttribute("data-oo-wb-nav-entity", it.entity);
      btn.appendChild(el("span", "oo-wb-nav-label", it.label || it.entity));
      const cntText = typeof it.count === "number" ? String(it.count) : "";
      if (cntText !== "") {
        const badgeCls = it.active_count > 0 ? "oo-wb-nav-badge oo-wb-nav-badge-warn" : "oo-wb-nav-badge";
        btn.appendChild(el("span", badgeCls, cntText));
      }
      btn.addEventListener("click", () => onSelectEntity && onSelectEntity(it.entity, it.label || it.entity));
      gWrap.appendChild(btn);
    }
    aside.appendChild(gWrap);
  }
  if (dashboard.has_inbox_nav) {
    const ibGroup = el("div", "oo-wb-nav-group");
    ibGroup.setAttribute("data-oo-wb-nav-group", "inbox");
    const ibBtn = el("button", "oo-wb-nav-item" + (activeView === "inbox" ? " oo-wb-nav-active" : ""), "");
    ibBtn.type = "button";
    ibBtn.setAttribute("data-oo-wb-nav", "inbox");
    ibBtn.appendChild(el("span", "oo-wb-nav-label", "\uD83D\uDCE5 协作待办"));
    if (dashboard.inbox_count > 0) {
      ibBtn.appendChild(el("span", "oo-wb-nav-badge oo-wb-nav-badge-warn", String(dashboard.inbox_count)));
    }
    ibBtn.addEventListener("click", () => onSelectInbox && onSelectInbox());
    ibGroup.appendChild(ibBtn);
    aside.appendChild(ibGroup);
  }
  return aside;
}
function renderEntityTableCreateButtons(el, createActions, sid, { invokeServerTool, executeWriteAction }) {
  if (!Array.isArray(createActions) || createActions.length === 0)
    return null;
  const bar = el("div", "oo-actions oo-actions-inline oo-wb-table-creates");
  for (const act of createActions) {
    const isDanger = act.style === "danger";
    const btn = el("button", isDanger ? "oo-btn oo-btn-danger" : "oo-btn oo-btn-primary", `${isDanger ? "⚠" : "+"} ${act.label || formatActionLabel(act.action, act.description)}`);
    btn.type = "button";
    btn.setAttribute("data-oo-table-create", act.action || "");
    btn.title = act.description || act.action || "";
    btn.addEventListener("click", () => dispatchGlobalAction(act, sid, { invokeServerTool, executeWriteAction }));
    bar.appendChild(btn);
  }
  return bar;
}
function renderRowActionButtons(el, actions, pkStr, sid, { invokeServerTool, executeWriteAction }) {
  const host = el("div", "oo-wb-row-actions");
  host.setAttribute("data-oo-row-actions", String(pkStr || ""));
  for (const act of actions || []) {
    const isDanger = act.style === "danger";
    const btn = el("button", "oo-btn oo-btn-sm " + (isDanger ? "oo-btn-danger" : "oo-btn-primary"), act.label || formatActionLabel(act.action, act.description));
    btn.type = "button";
    btn.setAttribute("data-oo-row-action", act.action || "");
    btn.title = act.description || act.action || "";
    btn.addEventListener("click", (ev) => {
      if (ev && typeof ev.stopPropagation === "function")
        ev.stopPropagation();
      dispatchInlineAction(act, sid, { invokeServerTool, executeWriteAction });
    });
    host.appendChild(btn);
  }
  return host;
}
function renderSituationHome(el, card, state, { invokeServerTool, executeWriteAction, renderInboxSection, renderRepliesSection, onToggleStaffQueue, render }) {
  const p = card.payload || {};
  const d = p.dashboard || {};
  const sid = card.session_id || state.activeSessionId;
  const wrap = el("div", "oo-wb-home");
  wrap.setAttribute("data-oo-wb-home", "1");
  if (state._wbSubView === "inbox") {
    const ibHead = el("div", "oo-wb-section-head");
    ibHead.appendChild(el("div", "oo-wb-section-title", "\uD83D\uDCE5 协作待办与协作者回执"));
    const backHome = el("button", "oo-btn oo-btn-sm", "← 返回今日工作台");
    backHome.type = "button";
    backHome.addEventListener("click", () => {
      state._wbSubView = "home";
      render();
    });
    ibHead.appendChild(backHome);
    wrap.appendChild(ibHead);
    if (typeof renderRepliesSection === "function")
      renderRepliesSection(wrap, card);
    if (typeof renderInboxSection === "function")
      renderInboxSection(wrap, card);
    return wrap;
  }
  if (state.hideSessionBar || !Array.isArray(state.sessions) || state.sessions.length === 0) {
    const miniHead = el("div", "oo-wb-mini-head");
    const miniLeft = el("div", "oo-actions oo-actions-inline");
    miniLeft.appendChild(el("strong", "", `${d.world_display_name || p.ontology_label || card.ontology} · ${p.role && p.role.display_name || card.title}`));
    const actorObj = card.actor || {};
    if (actorObj.rls_tags && Object.keys(actorObj.rls_tags).length > 0) {
      const rlMap = actorObj.rls_labels && typeof actorObj.rls_labels === "object" ? actorObj.rls_labels : {};
      const rvlMap = actorObj.rls_value_labels && typeof actorObj.rls_value_labels === "object" ? actorObj.rls_value_labels : {};
      const scopeTxt = Object.entries(actorObj.rls_tags).map(([k, v]) => `${formatFieldLabel(k, rlMap[k] || "")}：${rvlMap[k] || formatStatus(v)}`).join("，");
      miniLeft.appendChild(el("span", "oo-badge", `数据范围：${scopeTxt}`));
    }
    miniHead.appendChild(miniLeft);
    const mActs = el("div", "oo-actions oo-actions-inline");
    const managedPubRoles = Array.isArray(p.role && p.role.managed_public_roles) ? p.role.managed_public_roles : [];
    if (managedPubRoles.length > 0 && typeof onToggleStaffQueue === "function") {
      const waitingTotal = managedPubRoles.reduce((acc, m) => acc + (Number(m && m.waiting_count) || 0), 0);
      const qOpen = Boolean(state._staffQueue && state._staffQueue.open);
      const qLbl = qOpen ? "收起接待" : waitingTotal > 0 ? `\uD83D\uDCAC 接待队列 (${waitingTotal})` : "\uD83D\uDCAC 接待队列";
      const qBtn = el("button", "oo-btn oo-btn-sm" + (waitingTotal > 0 ? " oo-btn-primary" : ""), qLbl);
      qBtn.type = "button";
      qBtn.setAttribute("data-oo-staff-queue-toggle", "1");
      qBtn.addEventListener("click", () => onToggleStaffQueue());
      mActs.appendChild(qBtn);
    }
    if (Array.isArray(p.role && p.role.sops) && p.role.sops.length > 0) {
      const sopBtn = el("button", "oo-btn oo-btn-sm", state._sopDrawerOpen ? "收起指引" : "? 岗位指引");
      sopBtn.type = "button";
      sopBtn.setAttribute("data-oo-sop-toggle", "1");
      sopBtn.addEventListener("click", () => {
        state._sopDrawerOpen = !state._sopDrawerOpen;
        render();
      });
      mActs.appendChild(sopBtn);
    }
    const refBtn = el("button", "oo-btn oo-btn-sm", "↻ 刷新");
    refBtn.type = "button";
    refBtn.addEventListener("click", () => invokeServerTool("get_role_handbook", { session_id: sid }, "正在刷新工作台...", { replaceTop: true }));
    mActs.appendChild(refBtn);
    miniHead.appendChild(mActs);
    wrap.appendChild(miniHead);
  }
  if (d.onboarding) {
    const ob = el("div", "oo-wb-onboarding");
    ob.setAttribute("data-oo-wb-onboarding", "1");
    ob.appendChild(el("div", "oo-wb-onboarding-title", `\uD83D\uDE80 ${d.onboarding.title || "首次启用引导"}`));
    if (d.onboarding.subtitle)
      ob.appendChild(el("div", "oo-wb-onboarding-sub", d.onboarding.subtitle));
    const obActs = el("div", "oo-actions oo-actions-inline");
    for (const act of d.onboarding.actions || []) {
      const isDanger = act.style === "danger";
      const btn = el("button", isDanger ? "oo-btn oo-btn-danger" : "oo-btn oo-btn-primary", `${isDanger ? "⚠" : "⚡"} ${act.label || formatActionLabel(act.name, act.description)}`);
      btn.type = "button";
      btn.setAttribute("data-oo-onboarding-action", act.name || "");
      btn.addEventListener("click", () => dispatchGlobalAction(act, sid, { invokeServerTool, executeWriteAction }));
      obActs.appendChild(btn);
    }
    ob.appendChild(obActs);
    wrap.appendChild(ob);
  } else if (Array.isArray(d.kpi_strip) && d.kpi_strip.length > 0) {
    const strip = el("div", "oo-wb-kpi-strip");
    strip.setAttribute("data-oo-wb-kpi-strip", "1");
    for (const k of d.kpi_strip) {
      const hasTarget = Boolean(k && k.entity);
      const kCard = el(hasTarget ? "button" : "div", hasTarget ? "oo-wb-kpi-card oo-wb-kpi-clickable" : "oo-wb-kpi-card oo-wb-kpi-static", "");
      if (hasTarget) {
        kCard.type = "button";
        kCard.setAttribute("data-oo-wb-kpi-entity", k.entity);
        kCard.title = `点击查看「${k.entity_label || k.entity}」`;
      }
      kCard.setAttribute("data-oo-wb-kpi", k.label || "");
      kCard.appendChild(el("div", "oo-wb-kpi-label", k.label || ""));
      kCard.appendChild(el("div", "oo-wb-kpi-val", k.formatted_value || k.value || "0"));
      if (k.subtitle)
        kCard.appendChild(el("div", "oo-wb-kpi-sub", k.subtitle));
      if (hasTarget) {
        kCard.addEventListener("click", () => {
          const hasWhere = k.where && typeof k.where === "object" && Object.keys(k.where).length > 0;
          invokeServerTool("query_objects", {
            session_id: sid,
            entity: k.entity,
            ...hasWhere ? { where: k.where, limit: 1 } : { limit: 20, view_mode: "table" }
          }, `正在查看「${k.entity_label || k.entity}」...`);
        });
      }
      strip.appendChild(kCard);
    }
    wrap.appendChild(strip);
  }
  const queues = Array.isArray(d.active_queues) ? d.active_queues : [];
  const primaryActions = Array.isArray(d.primary_actions) ? d.primary_actions : [];
  const otherWrites = Array.isArray(d.other_write_actions) ? d.other_write_actions : [];
  const secReadonly = Array.isArray(d.secondary_readonly) ? d.secondary_readonly : [];
  const qHead = el("div", "oo-wb-section-head");
  const qTitleWrap = el("div", "oo-wb-section-title-wrap");
  qTitleWrap.appendChild(el("span", "oo-wb-section-title", "⚡ 此刻待处理"));
  qTitleWrap.appendChild(el("span", d.total_live_docs > 0 ? "oo-pill oo-pill-warn" : "oo-pill oo-pill-ok", d.total_live_docs > 0 ? `${d.total_live_docs} 笔进行中单据` : "已全部清零"));
  qHead.appendChild(qTitleWrap);
  const globalBar = el("div", "oo-actions oo-actions-inline oo-wb-global-actions");
  globalBar.setAttribute("data-oo-wb-primary-actions", "1");
  const onboardingNames = new Set((d.onboarding && d.onboarding.actions || []).map((a) => a.name));
  const visiblePrimary = primaryActions.filter((a) => !onboardingNames.has(a.name));
  for (const act of visiblePrimary.slice(0, 4)) {
    const isDanger = act.style === "danger";
    const btn = el("button", "oo-btn oo-btn-sm " + (isDanger ? "oo-btn-danger" : "oo-btn-primary"), `${isDanger ? "⚠" : "+"} ${act.label || formatActionLabel(act.name, act.description)}`);
    btn.type = "button";
    btn.setAttribute("data-oo-primary-action", act.name || "");
    btn.title = act.description || act.name || "";
    btn.addEventListener("click", () => dispatchGlobalAction(act, sid, { invokeServerTool, executeWriteAction }));
    globalBar.appendChild(btn);
  }
  const extraToolsCount = Math.max(0, visiblePrimary.length - 4) + otherWrites.length + secReadonly.length;
  if (extraToolsCount > 0) {
    const moreBtn = el("button", "oo-btn oo-btn-sm", state._wbToolsOpen ? "收起更多 ▴" : `\uD83D\uDD0D 更多查询/工具 (${extraToolsCount}) ▾`);
    moreBtn.type = "button";
    moreBtn.setAttribute("data-oo-wb-more-tools", "1");
    moreBtn.addEventListener("click", () => {
      state._wbToolsOpen = !state._wbToolsOpen;
      render();
    });
    globalBar.appendChild(moreBtn);
  }
  qHead.appendChild(globalBar);
  wrap.appendChild(qHead);
  if (state._wbToolsOpen && extraToolsCount > 0) {
    const toolsDrawer = el("div", "oo-wb-tools-drawer");
    toolsDrawer.setAttribute("data-oo-wb-tools-drawer", "1");
    for (const act of [...visiblePrimary.slice(4), ...otherWrites]) {
      const isDanger = act.style === "danger";
      const btn = el("button", "oo-btn oo-btn-sm " + (isDanger ? "oo-btn-danger" : ""), `${isDanger ? "⚠" : "⚡"} ${act.label || formatActionLabel(act.name, act.description)}`);
      btn.type = "button";
      btn.addEventListener("click", () => dispatchGlobalAction(act, sid, { invokeServerTool, executeWriteAction }));
      toolsDrawer.appendChild(btn);
    }
    for (const ro of secReadonly) {
      const tName = `${ro.service}.${ro.operation}`;
      const lbl = ro.display_label || formatActionLabel(tName, ro.description);
      const btn = el("button", "oo-btn oo-btn-sm", `\uD83D\uDD0D ${lbl}`);
      btn.type = "button";
      btn.addEventListener("click", () => {
        const schema = ro.input_schema;
        const propCount = schema && schema.properties ? Object.keys(schema.properties).length : 0;
        const { service, operation } = splitServiceTarget(tName);
        invokeServerTool("call_readonly_service", { session_id: sid, service, operation, params: {}, form_only: propCount > 0 }, propCount > 0 ? `正在打开「${lbl}」查询表单...` : `正在查询「${lbl}」...`);
      });
      toolsDrawer.appendChild(btn);
    }
    wrap.appendChild(toolsDrawer);
  }
  const qBox = el("div", "oo-wb-queues");
  qBox.setAttribute("data-oo-wb-queues", "1");
  if (queues.length === 0) {
    const emptyQ = el("div", "oo-wb-empty-queue");
    emptyQ.appendChild(el("div", "oo-kv", d.onboarding ? "完成上方首次初始化后，进行中的日常单据将自动汇总在此，并可直接行尾一键推进。" : "✨ 此刻暂无进行中的待处理单据；可通过右上角发起新业务，或从左侧导航查看全部台账与配置。"));
    qBox.appendChild(emptyQ);
  } else {
    if (state._wbActiveQueueSessionId !== sid || !state._wbActiveQueueEntity || !queues.some((q) => q.entity === state._wbActiveQueueEntity)) {
      state._wbActiveQueueSessionId = sid;
      state._wbActiveQueueEntity = queues[0].entity;
    }
    if (queues.length > 1) {
      const tabBar = el("div", "oo-tabs oo-wb-queue-tabs");
      for (const q of queues) {
        const isAct = q.entity === state._wbActiveQueueEntity;
        const tBtn = el("button", "oo-btn oo-btn-sm" + (isAct ? " oo-btn-primary oo-tab-active" : ""), `${q.entity_label}（${q.total_live}）`);
        tBtn.type = "button";
        tBtn.setAttribute("data-oo-queue-tab", q.entity);
        tBtn.addEventListener("click", () => {
          state._wbActiveQueueEntity = q.entity;
          render();
        });
        tabBar.appendChild(tBtn);
      }
      qBox.appendChild(tabBar);
    }
    const activeQ = queues.find((q) => q.entity === state._wbActiveQueueEntity) || queues[0];
    const pkField = activeQ.primary_key_field;
    const cols = Array.isArray(activeQ.columns) ? activeQ.columns : [];
    const refLabels = activeQ.ref_labels || {};
    const stateLabels = activeQ.state_labels || {};
    const rowActionsMap = activeQ.row_actions || {};
    const tblWrap = el("div", "oo-table-wrap");
    const tbl = el("table", "oo-table oo-wb-queue-table");
    const thead = el("thead", "");
    const trH = el("tr", "");
    for (const c of cols)
      trH.appendChild(el("th", "", c.label || c.name));
    trH.appendChild(el("th", "oo-wb-act-col", "操作"));
    thead.appendChild(trH);
    tbl.appendChild(thead);
    const tbody = el("tbody", "");
    for (const row of activeQ.rows || []) {
      const pkVal = row[pkField];
      const pkStr = pkVal !== undefined && pkVal !== null ? String(pkVal) : "";
      const tr = el("tr", "oo-row-clickable");
      tr.setAttribute("data-oo-queue-row", pkStr);
      tr.addEventListener("click", () => {
        if (!pkStr)
          return;
        invokeServerTool("query_objects", { session_id: sid, entity: activeQ.entity, where: { [pkField]: pkVal }, limit: 1 }, `正在查看 ${pkStr} 详情...`);
      });
      for (const c of cols) {
        const rawV = row[c.name];
        const mappedRef = refLabels[c.name] && rawV !== null && rawV !== undefined ? refLabels[c.name][String(rawV)] : null;
        const txt = mappedRef ? mappedRef : c.choice_labels && rawV !== null && rawV !== undefined && c.choice_labels[String(rawV)] ? String(c.choice_labels[String(rawV)]) : ENUM_VALUE_FIELDS.has(c.name) && typeof rawV === "string" ? formatStatus(rawV, stateLabels) : formatValue(rawV, c.name, c.label || "");
        const td = el("td", txt.length > 12 ? "oo-cell-wrap" : "");
        const pillCls = !mappedRef ? semanticPillClass(c.name, rawV) : "";
        if (pillCls)
          td.appendChild(el("span", pillCls, txt));
        else
          td.textContent = txt;
        tr.appendChild(td);
      }
      const actTd = el("td", "oo-wb-act-cell");
      const rActs = rowActionsMap[pkStr] || [];
      if (rActs.length > 0) {
        actTd.appendChild(renderRowActionButtons(el, rActs, pkStr, sid, { invokeServerTool, executeWriteAction }));
      } else {
        const viewBtn = el("button", "oo-btn oo-btn-sm", "查看");
        viewBtn.type = "button";
        actTd.appendChild(viewBtn);
      }
      tr.appendChild(actTd);
      tbody.appendChild(tr);
    }
    tbl.appendChild(tbody);
    tblWrap.appendChild(tbl);
    qBox.appendChild(tblWrap);
    if (activeQ.total_live > (activeQ.rows || []).length) {
      const foot = el("div", "oo-actions oo-actions-inline");
      const allBtn = el("button", "oo-btn oo-btn-sm", `查看全部 ${activeQ.entity_label}（${activeQ.total_live} 条）→`);
      allBtn.type = "button";
      allBtn.addEventListener("click", () => invokeServerTool("query_objects", { session_id: sid, entity: activeQ.entity, limit: 20, view_mode: "table" }, `正在加载全部 ${activeQ.entity_label}...`));
      foot.appendChild(allBtn);
      qBox.appendChild(foot);
    }
  }
  wrap.appendChild(qBox);
  const hasReplies = Array.isArray(p.replies) && p.replies.some((r) => !state.dismissedReplies || !state.dismissedReplies.has(r.item_id));
  const hasInbox = p.inbox && Array.isArray(p.inbox.items) && p.inbox.items.length > 0;
  if (hasReplies && typeof renderRepliesSection === "function") {
    renderRepliesSection(wrap, card);
  }
  if (hasInbox && typeof renderInboxSection === "function") {
    renderInboxSection(wrap, card);
  }
  return wrap;
}

// ../antigravity-openontology/ui/src/schema_form.js
function buildSchemaFormWithCtx(ctx, {
  sessionId,
  targetName,
  displayLabel,
  readonly,
  inputSchema,
  initialParams,
  lockedFields,
  description,
  requiresConfirm = false,
  actionStyle = null,
  mode = "live",
  onClose
}) {
  const { documentRef, root, state, el, invokeServerTool, executeWriteAction, renderAttachmentInput } = ctx;
  const schema = inputSchema && inputSchema.properties && Object.keys(inputSchema.properties).length > 0 ? inputSchema : inferSchemaFromParams(initialParams);
  const props = schema.properties || {};
  const requiredSet = new Set(Array.isArray(schema.required) ? schema.required : []);
  const locked = lockedFields && typeof lockedFields === "object" ? lockedFields : {};
  const init = { ...initialParams && typeof initialParams === "object" ? initialParams : {}, ...locked };
  const form = el("form", "oo-form");
  form.setAttribute("data-oo-form-target", targetName);
  form.addEventListener("input", () => {
    state.isFormDirty = true;
  });
  form.addEventListener("change", () => {
    state.isFormDirty = true;
  });
  const niceLabel = displayLabel || formatActionLabel(targetName, description);
  const head = el("div", "oo-form-head");
  head.appendChild(el("span", "", `${readonly ? "\uD83D\uDD0D 查询条件" : "⚡ 填写信息"} · ${niceLabel}`));
  if (description && description !== niceLabel && description !== targetName && !description.includes("->")) {
    head.appendChild(el("span", "oo-badge", description));
  }
  form.appendChild(head);
  const grid = el("div", "oo-form-grid");
  const advGrid = el("div", "oo-form-grid");
  const controls = new Map;
  const hiddenLockedValues = {};
  let advCount = 0;
  const errBox = el("div", "oo-form-err", "");
  errBox.style.display = "none";
  const clearFormErr = () => {
    errBox.textContent = "";
    errBox.style.display = "none";
  };
  for (const [fname, fschema] of Object.entries(props)) {
    const isLocked = fname in locked && locked[fname] !== undefined && locked[fname] !== null;
    if (isLocked && typeof onClose === "function") {
      hiddenLockedValues[fname] = locked[fname];
      continue;
    }
    const fieldBox = el("div", "oo-field");
    const lbl = documentRef.createElement("label");
    const rawDescOrTitle = fschema && fschema.description && /[\u4e00-\u9fff]/.test(String(fschema.description)) && String(fschema.description) || fschema && fschema.title && /[\u4e00-\u9fff]/.test(String(fschema.title)) && String(fschema.title) || "";
    const cleanRawTitle = rawDescOrTitle ? rawDescOrTitle.split(/[：:。，,\n]/)[0].replace(/[（(][^）)]*[）)]?/g, "").trim() : "";
    const fieldTitle = cleanRawTitle ? cleanRawTitle.slice(0, 16) : formatFieldLabel(fname);
    lbl.textContent = fieldTitle;
    lbl.title = rawDescOrTitle || fname;
    if (requiredSet.has(fname))
      lbl.appendChild(el("span", "oo-req", "*"));
    if (isLocked)
      lbl.appendChild(el("span", "oo-badge oo-badge-mask", "\uD83D\uDD12 已锁定"));
    if (fschema && fschema["x-oo-auto-generated"])
      lbl.appendChild(el("span", "oo-badge", "自动生成"));
    fieldBox.appendChild(lbl);
    const ftype = resolvePropType(fschema);
    const isAttachmentField = Boolean(fschema && (fschema["x-oo-attachment"] || fschema.format === "oo-attachment" || Array.isArray(fschema.anyOf) && fschema.anyOf.some((s) => s && (s["x-oo-attachment"] || s.format === "oo-attachment"))));
    const itemObjSchema = resolveArrayItemObjectSchema(fschema, schema);
    const isMaskedField = Boolean(fschema && fschema["x-oo-masked"]);
    const rawInitCandidate = fname in init ? init[fname] : fschema.default;
    const maskedRedactedInit = isMaskedField && rawInitCandidate === "***";
    const draftCtx = state && state._lastSubmittedFormDraft;
    const restoredMaskedDraft = maskedRedactedInit && draftCtx && draftCtx.sessionId === (sessionId || state.activeSessionId) && draftCtx.action === targetName && draftCtx.params && Object.prototype.hasOwnProperty.call(draftCtx.params, fname) && draftCtx.params[fname] !== "***" ? draftCtx.params[fname] : "";
    const rawInit = maskedRedactedInit ? restoredMaskedDraft : rawInitCandidate;
    if (isAttachmentField && typeof renderAttachmentInput === "function") {
      fieldBox.className = "oo-field oo-field-wide";
      const attHandle = renderAttachmentInput({
        fname,
        fieldTitle,
        initialValue: rawInit,
        disabled: isLocked,
        sessionId: sessionId || state.activeSessionId
      });
      fieldBox.appendChild(attHandle.node);
      controls.set(fname, {
        ctrl: attHandle.node,
        ftype: "attachment",
        required: requiredSet.has(fname),
        label: fieldTitle,
        getValue: attHandle.getValue
      });
      grid.appendChild(fieldBox);
      continue;
    }
    if (itemObjSchema) {
      fieldBox.className = "oo-field oo-field-wide";
      const itemProps = itemObjSchema.properties || {};
      const itemReqSet = new Set(Array.isArray(itemObjSchema.required) ? itemObjSchema.required : []);
      const editorWrap = el("div", "oo-line-editor");
      editorWrap.setAttribute("data-oo-line-editor", fname);
      const tbl = el("table", "oo-table oo-line-table");
      const thead = documentRef.createElement("thead");
      const trH = documentRef.createElement("tr");
      for (const [subK, subS] of Object.entries(itemProps)) {
        let subLabel = subK;
        if (subS && subS.description && /[\u4e00-\u9fff]/.test(String(subS.description))) {
          const rawD = String(subS.description).split(/[：:。，,\n]/)[0].trim();
          subLabel = rawD.replace(/[（(][^）)]*[）)]?/g, "").trim().slice(0, 12) || rawD.slice(0, 12);
        }
        const th = el("th", "", subLabel + (itemReqSet.has(subK) ? " *" : ""));
        th.title = subS && subS.description || subK;
        trH.appendChild(th);
      }
      trH.appendChild(el("th", "", "操作"));
      thead.appendChild(trH);
      tbl.appendChild(thead);
      const tbody = documentRef.createElement("tbody");
      const rowEntries = [];
      const qtyKey = Object.keys(itemProps).find((k) => /^(?:qty|quantity|count|num|units|pieces)$/i.test(k) || /^(?:qty|quantity)_/i.test(k) || /_(?:qty|quantity|count|units|pieces)$/i.test(k)) || Object.keys(itemProps).find((k) => {
        const sc = itemProps[k];
        if (!sc || typeof sc !== "object")
          return false;
        const t = resolvePropType(sc);
        if (t !== "integer" && t !== "number" && t !== "decimal")
          return false;
        const desc = String(sc.description || sc.title || "");
        return /(?:数量|吨数|件数|台数|套数|重量)/.test(desc) && !/(?:单价|价格|金额|税率|费率|合计)/.test(desc);
      }) || null;
      const priceKey = Object.keys(itemProps).find((k) => /(unit_price|price|unit_cost|unit_fee)/i.test(k) && !RATE_FIELD_RE.test(k));
      const taxKey = Object.keys(itemProps).find((k) => /^(?:tax_amount|vat_amount|tax)$/i.test(k) || /_tax_amount$/i.test(k));
      const taxRateKey = Object.keys(itemProps).find((k) => /(?:^tax_rate$|_tax_rate$|^vat_rate$|^rate$)/i.test(k));
      const amountKey = Object.keys(itemProps).find((k) => k !== taxKey && k !== taxRateKey && /(?:amount|subtotal|net_value|unit_price|price|cost|fee|total)/i.test(k) && !RATE_FIELD_RE.test(k) && !COUNT_FIELD_RE.test(k)) || null;
      const summaryLine = el("div", "oo-line-summary", "");
      const currencySym = resolveCurrencySymbol(init.currency || fschema && fschema["x-oo-currency"] || "");
      const updateLineSummary = () => {
        if (rowEntries.length === 0) {
          summaryLine.textContent = "共 0 行明细";
          return;
        }
        if (qtyKey && priceKey) {
          let amtScaled = 0n;
          let taxScaled = 0n;
          for (const re of rowEntries) {
            const q = _parseScaledDecimal(re.cellCtrls.get(qtyKey)?.ctrl?.value ?? "0", 4);
            const p = _parseScaledDecimal(re.cellCtrls.get(priceKey)?.ctrl?.value ?? "0", 4);
            let lineScaled = 0n;
            if (q !== null && p !== null && q > 0n && p > 0n) {
              lineScaled = q * p / 10000n;
              amtScaled += lineScaled;
            }
            if (taxKey) {
              const t = _parseScaledDecimal(re.cellCtrls.get(taxKey)?.ctrl?.value ?? "0", 4);
              if (t !== null)
                taxScaled += t;
            } else if (taxRateKey && lineScaled > 0n) {
              const r = _parseScaledDecimal(re.cellCtrls.get(taxRateKey)?.ctrl?.value ?? "0", 4);
              if (r !== null && r > 0n) {
                taxScaled += (lineScaled * r + 5000n) / 10000n;
              }
            }
          }
          if (taxKey || taxRateKey) {
            const grand = amtScaled + taxScaled;
            summaryLine.textContent = `共 ${rowEntries.length} 行明细 · 不含税合计：${currencySym}${_formatScaledDecimal(amtScaled, 4)} · 预估税额：${currencySym}${_formatScaledDecimal(taxScaled, 4)} · 价税合计：${currencySym}${_formatScaledDecimal(grand, 4)}`;
          } else {
            summaryLine.textContent = `共 ${rowEntries.length} 行明细 · 预估合计：${currencySym}${_formatScaledDecimal(amtScaled, 4)}`;
          }
        } else if (amountKey) {
          let amtScaled = 0n;
          let taxScaled = 0n;
          for (const re of rowEntries) {
            const a = _parseScaledDecimal(re.cellCtrls.get(amountKey)?.ctrl?.value ?? "0", 4);
            if (a !== null)
              amtScaled += a;
            if (taxKey) {
              const t = _parseScaledDecimal(re.cellCtrls.get(taxKey)?.ctrl?.value ?? "0", 4);
              if (t !== null)
                taxScaled += t;
            } else if (taxRateKey && a !== null) {
              const r = _parseScaledDecimal(re.cellCtrls.get(taxRateKey)?.ctrl?.value ?? "0", 4);
              if (r !== null && r > 0n) {
                taxScaled += (a * r + 5000n) / 10000n;
              }
            }
          }
          if (taxKey || taxRateKey) {
            const grand = amtScaled + taxScaled;
            summaryLine.textContent = `共 ${rowEntries.length} 行明细 · 不含税合计：${currencySym}${_formatScaledDecimal(amtScaled, 4)} · 预估税额：${currencySym}${_formatScaledDecimal(taxScaled, 4)} · 价税合计：${currencySym}${_formatScaledDecimal(grand, 4)}`;
          } else {
            summaryLine.textContent = `共 ${rowEntries.length} 行明细 · 预估合计：${currencySym}${_formatScaledDecimal(amtScaled, 4)}`;
          }
        } else {
          summaryLine.textContent = `共 ${rowEntries.length} 行明细`;
        }
      };
      const addLineRow = (seedObj = {}) => {
        clearFormErr();
        const tr = documentRef.createElement("tr");
        const cellCtrls = new Map;
        for (const [subK, subS] of Object.entries(itemProps)) {
          const td = documentRef.createElement("td");
          const subType = resolvePropType(subS);
          const subChoiceLabels = subS && subS["x-oo-choice-labels"] || null;
          let subCtrl;
          if (subType === "ref_select") {
            subCtrl = el("select", "oo-input oo-line-input");
            const opts = subS["x-oo-options"] || [];
            const hasSeed = seedObj && seedObj[subK] !== undefined && seedObj[subK] !== null && String(seedObj[subK]) !== "";
            const autoSelectSoleSub = !hasSeed && itemReqSet.has(subK) && opts.length === 1;
            if (!autoSelectSoleSub) {
              const blank = el("option", "", "-- 请选择 --");
              blank.value = "";
              subCtrl.appendChild(blank);
            }
            for (const item of opts) {
              const o = el("option", "", String(item.label || item.value));
              o.value = String(item.value);
              if (item.meta && item.meta.unit_price !== undefined)
                o.dataset.ooUnitPrice = String(item.meta.unit_price);
              if (hasSeed && String(seedObj[subK]) === String(item.value) || autoSelectSoleSub) {
                o.selected = true;
                subCtrl.value = String(item.value);
              }
              subCtrl.appendChild(o);
            }
            subCtrl.addEventListener("change", () => {
              const sel = subCtrl.options && subCtrl.options[subCtrl.selectedIndex];
              const autoP = sel && sel.dataset ? sel.dataset.ooUnitPrice : "";
              const pEntry = priceKey ? cellCtrls.get(priceKey) : null;
              if (autoP && pEntry && pEntry.ctrl && (!pEntry.ctrl.value.trim() || pEntry.ctrl.dataset.ooAutoPrice === pEntry.ctrl.value.trim())) {
                pEntry.ctrl.value = autoP;
                pEntry.ctrl.dataset.ooAutoPrice = autoP;
                updateLineSummary();
              }
            });
          } else if (subType === "enum") {
            subCtrl = el("select", "oo-input oo-line-input");
            for (const ov of subS.enum) {
              const o = el("option", "", formatStatus(ov, subChoiceLabels));
              o.value = String(ov);
              if (seedObj && seedObj[subK] !== undefined && String(seedObj[subK]) === String(ov))
                o.selected = true;
              subCtrl.appendChild(o);
            }
          } else {
            subCtrl = el("input", "oo-input oo-line-input");
            if (subType === "decimal") {
              subCtrl.type = "text";
              subCtrl.setAttribute("inputmode", "decimal");
            } else {
              subCtrl.type = subType === "integer" || subType === "number" ? "number" : "text";
              if (subType === "integer")
                subCtrl.step = "1";
              else if (subType === "number")
                subCtrl.step = "any";
            }
            const initCell = seedObj && seedObj[subK] !== undefined ? seedObj[subK] : subS.default;
            if (initCell !== undefined && initCell !== null)
              subCtrl.value = String(initCell);
            if (subS && subS.description)
              subCtrl.placeholder = String(subS.description);
          }
          subCtrl.setAttribute("data-oo-sub-field", subK);
          if (subK === qtyKey || subK === priceKey || subK === amountKey || subK === taxKey || subK === taxRateKey) {
            subCtrl.addEventListener("input", () => updateLineSummary());
            subCtrl.addEventListener("change", () => updateLineSummary());
          }
          if (isLocked)
            subCtrl.disabled = true;
          cellCtrls.set(subK, { ctrl: subCtrl, ftype: subType, required: itemReqSet.has(subK), label: subS.description || subK });
          td.appendChild(subCtrl);
          tr.appendChild(td);
        }
        const tdAct = documentRef.createElement("td");
        const delBtn = el("button", "oo-btn oo-btn-danger", "删除");
        delBtn.type = "button";
        delBtn.disabled = isLocked;
        const entryObj = { tr, cellCtrls };
        delBtn.addEventListener("click", () => {
          const idx = rowEntries.indexOf(entryObj);
          if (idx >= 0)
            rowEntries.splice(idx, 1);
          tr.remove();
          clearFormErr();
          updateLineSummary();
        });
        tdAct.appendChild(delBtn);
        tr.appendChild(tdAct);
        tbody.appendChild(tr);
        rowEntries.push(entryObj);
        updateLineSummary();
      };
      const isNullableArr = Array.isArray(fschema.anyOf) && fschema.anyOf.some((s) => s && s.type === "null");
      const isOptionalArray = !requiredSet.has(fname) || isNullableArr || fschema.default === null || Array.isArray(fschema.default) && fschema.default.length === 0;
      const seedRows = Array.isArray(rawInit) && rawInit.length > 0 ? rawInit : isOptionalArray ? [] : [{}];
      for (const sr of seedRows)
        addLineRow(sr && typeof sr === "object" ? sr : {});
      updateLineSummary();
      tbl.appendChild(tbody);
      const tblWrap = el("div", "oo-table-wrap");
      tblWrap.appendChild(tbl);
      editorWrap.appendChild(tblWrap);
      editorWrap.appendChild(summaryLine);
      if (!isLocked) {
        const addBar = el("div", "oo-actions");
        const addBtn = el("button", "oo-btn", "+ 添加明细行");
        addBtn.type = "button";
        addBtn.setAttribute("data-oo-add-line", fname);
        addBtn.addEventListener("click", () => addLineRow({}));
        addBar.appendChild(addBtn);
        editorWrap.appendChild(addBar);
      }
      controls.set(fname, {
        ctrl: editorWrap,
        ftype: "object_array",
        required: requiredSet.has(fname) && !isOptionalArray,
        optional: isOptionalArray,
        label: fieldTitle,
        rowEntries
      });
      fieldBox.appendChild(editorWrap);
      grid.appendChild(fieldBox);
      continue;
    }
    let ctrl;
    if (ftype === "ref_select") {
      ctrl = el("select", "oo-input");
      const opts = fschema["x-oo-options"] || [];
      const hasMatch = rawInit !== undefined && rawInit !== null && opts.some((o) => String(o.value) === String(rawInit));
      const autoSelectSole = !hasMatch && requiredSet.has(fname) && opts.length === 1;
      if (!hasMatch && !autoSelectSole) {
        const curHint = fschema["x-oo-current-value"] ? `（当前：${fschema["x-oo-current-value"]}）` : "";
        const blankOpt = el("option", "", `-- 请选择${curHint} --`);
        blankOpt.value = "";
        blankOpt.selected = true;
        ctrl.appendChild(blankOpt);
      }
      for (const item of opts) {
        const opt = el("option", "", String(item.label || item.value));
        opt.value = String(item.value);
        if (rawInit !== undefined && rawInit !== null && String(rawInit) === String(item.value) || autoSelectSole) {
          opt.selected = true;
          ctrl.value = String(item.value);
        }
        ctrl.appendChild(opt);
      }
      if (isLocked)
        ctrl.disabled = true;
    } else if (ftype === "enum") {
      ctrl = el("select", "oo-input");
      const chLabels = fschema && fschema["x-oo-choice-labels"] || null;
      for (const optVal of fschema.enum) {
        const opt = el("option", "", formatStatus(optVal, chLabels));
        opt.value = String(optVal);
        if (rawInit !== undefined && String(rawInit) === String(optVal))
          opt.selected = true;
        ctrl.appendChild(opt);
      }
      if (isLocked)
        ctrl.disabled = true;
    } else if (ftype === "boolean") {
      ctrl = el("input", "oo-checkbox");
      ctrl.type = "checkbox";
      ctrl.checked = Boolean(rawInit);
      if (isLocked)
        ctrl.disabled = true;
    } else if (ftype === "decimal") {
      ctrl = el("input", "oo-input");
      ctrl.type = "text";
      ctrl.setAttribute("inputmode", "decimal");
      if (rawInit !== undefined && rawInit !== null)
        ctrl.value = String(rawInit);
      if (isLocked) {
        ctrl.readOnly = true;
        ctrl.setAttribute("readonly", "readonly");
      }
    } else if (ftype === "integer" || ftype === "number") {
      ctrl = el("input", "oo-input");
      ctrl.type = "number";
      ctrl.step = ftype === "integer" ? "1" : "any";
      if (rawInit !== undefined && rawInit !== null)
        ctrl.value = String(rawInit);
      if (isLocked) {
        ctrl.readOnly = true;
        ctrl.setAttribute("readonly", "readonly");
      }
    } else {
      const isDateTimeField = Boolean(fschema && (fschema.format === "date-time" || Array.isArray(fschema.anyOf) && fschema.anyOf.some((s) => s && s.format === "date-time")));
      const initText = rawInit !== undefined && rawInit !== null ? typeof rawInit === "object" ? JSON.stringify(rawInit) : String(rawInit) : "";
      if (isDateTimeField && !isLocked) {
        ctrl = el("input", "oo-input");
        ctrl.type = "datetime-local";
        if (initText) {
          const hasTz = /(?:Z|[+-]\d{2}:?\d{2})$/.test(initText);
          if (hasTz) {
            const dtObj = new Date(initText);
            if (!Number.isNaN(dtObj.getTime())) {
              const pad = (n) => String(n).padStart(2, "0");
              ctrl.value = `${dtObj.getFullYear()}-${pad(dtObj.getMonth() + 1)}-${pad(dtObj.getDate())}T${pad(dtObj.getHours())}:${pad(dtObj.getMinutes())}`;
            }
          }
          if (!ctrl.value) {
            const mDt = initText.match(/^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})/);
            ctrl.value = mDt ? `${mDt[1]}T${mDt[2]}` : initText;
          }
        }
      } else {
        const useTextarea = !isLocked && (LONG_TEXT_FIELD_RE.test(fname) || initText.length > 24);
        if (useTextarea) {
          fieldBox.className = "oo-field oo-field-wide";
          ctrl = el("textarea", "oo-input oo-textarea");
          ctrl.rows = 3;
          if (initText)
            ctrl.value = initText;
        } else {
          ctrl = el("input", "oo-input");
          ctrl.type = "text";
          if (initText)
            ctrl.value = initText;
        }
      }
      if (isLocked) {
        ctrl.readOnly = true;
        ctrl.setAttribute("readonly", "readonly");
      }
    }
    ctrl.name = fname;
    ctrl.setAttribute("data-oo-field", fname);
    if (ctrl.tagName === "INPUT" && ctrl.type !== "checkbox" || ctrl.tagName === "TEXTAREA") {
      if (fschema && fschema["x-oo-auto-generated"]) {
        const rawPfx = String(fschema["x-oo-auto-prefix"] || "").replace(/\{YYYY\}/g, "2026").replace(/\{YY\}/g, "26").replace(/\{MM\}/g, "01");
        const stem = rawPfx ? rawPfx.endsWith("-") || rawPfx.endsWith("_") ? rawPfx : `${rawPfx}-` : "";
        const pfx = stem ? `${stem}001` : "自动编号";
        ctrl.placeholder = `留空则系统自动生成（如 ${pfx}）`;
      } else if (maskedRedactedInit) {
        ctrl.placeholder = "为保障数据安全，请重新输入新值";
      } else if (fschema && fschema["x-oo-ref-entity"] && (!fschema["x-oo-options"] || fschema["x-oo-options"].length === 0)) {
        const isCurPublic = Boolean(state.currentCard && state.currentCard.actor && state.currentCard.actor.role === "__public__");
        const curEntLabels = state.currentCard && state.currentCard.payload && state.currentCard.payload.entity_labels || {};
        const refLabelRaw = formatEntityLabel(fschema["x-oo-ref-entity"], curEntLabels);
        const refLabel = /^[A-Za-z][A-Za-z0-9_]*$/.test(String(refLabelRaw || "")) ? fieldTitle : refLabelRaw;
        ctrl.placeholder = isCurPublic ? "请输入编号（可先通过上方公开查询获取或联系对接人员）" : `当前暂无可用的${refLabel}，请先在工作台新增或直接填写编号`;
      } else if (fschema && fschema["x-oo-current-value"]) {
        ctrl.placeholder = `当前值：${fschema["x-oo-current-value"]}，请输入新${fieldTitle}`;
      } else if (fschema && fschema.description) {
        ctrl.placeholder = `请输入${fieldTitle}`;
      }
    }
    controls.set(fname, { ctrl, ftype, required: requiredSet.has(fname), label: fieldTitle });
    fieldBox.appendChild(ctrl);
    const isAdv = Boolean(fschema && fschema["x-oo-advanced"] && !requiredSet.has(fname) && !isLocked && (rawInit === undefined || rawInit === null || rawInit === ""));
    if (isAdv) {
      advGrid.appendChild(fieldBox);
      advCount += 1;
    } else {
      grid.appendChild(fieldBox);
    }
  }
  form.appendChild(grid);
  if (advCount > 0) {
    const advWrap = el("div", "oo-adv-wrap");
    const advToggle = el("button", "oo-btn oo-adv-toggle", `⚙ 高级选项（可选，${advCount} 项） ▸`);
    advToggle.type = "button";
    advGrid.style.display = "none";
    advGrid.className = "oo-form-grid oo-adv-grid";
    let advOpen = false;
    advToggle.addEventListener("click", () => {
      advOpen = !advOpen;
      advGrid.style.display = advOpen ? "" : "none";
      advToggle.textContent = `⚙ 高级选项（可选，${advCount} 项） ${advOpen ? "▾" : "▸"}`;
    });
    advWrap.append(advToggle, advGrid);
    form.appendChild(advWrap);
  }
  form.appendChild(errBox);
  const bar = el("div", "oo-actions");
  const isDangerStyle = actionStyle ? actionStyle === "danger" : Boolean(requiresConfirm);
  const submitLabel = readonly ? "执行查询" : requiresConfirm ? isDangerStyle ? "⚠ 预演并确认" : "✓ 预演并确认" : mode === "sandbox" ? "✓ 沙盘提交" : "✓ 提交";
  const submitBtn = el("button", isDangerStyle ? "oo-btn oo-btn-danger" : "oo-btn oo-btn-primary", submitLabel);
  submitBtn.type = "submit";
  bar.appendChild(submitBtn);
  let wantPreviewOnly = Boolean(requiresConfirm);
  if (!readonly && !requiresConfirm) {
    const previewBtn = el("button", "oo-btn", "预览结果");
    previewBtn.type = "button";
    previewBtn.setAttribute("data-oo-preview-btn", "true");
    previewBtn.addEventListener("click", () => {
      wantPreviewOnly = true;
      if (typeof form.requestSubmit === "function")
        form.requestSubmit();
      else if (form.dispatchEvent)
        form.dispatchEvent(new Event("submit", { cancelable: true }));
    });
    bar.appendChild(previewBtn);
  }
  if (typeof onClose === "function") {
    const closeBtn = el("button", "oo-btn", "收起");
    closeBtn.type = "button";
    closeBtn.addEventListener("click", () => onClose());
    bar.appendChild(closeBtn);
  }
  form.appendChild(bar);
  form.addEventListener("submit", async (ev) => {
    if (ev && typeof ev.preventDefault === "function")
      ev.preventDefault();
    if (readonly) {
      for (const n of root.querySelectorAll('[data-oo-readonly-result="1"]'))
        n.remove();
    }
    const doPreviewOnly = wantPreviewOnly || Boolean(requiresConfirm);
    wantPreviewOnly = Boolean(requiresConfirm);
    errBox.style.display = "none";
    errBox.textContent = "";
    const values = { ...hiddenLockedValues };
    for (const [fname, meta] of controls.entries()) {
      if (meta.ftype === "attachment" && typeof meta.getValue === "function") {
        const attVal = meta.getValue();
        if (!attVal) {
          if (meta.required) {
            errBox.textContent = `请上传必填附件：${meta.label}`;
            errBox.style.display = "";
            return;
          }
          continue;
        }
        values[fname] = attVal;
        continue;
      }
      if (meta.ftype === "object_array") {
        const arrOut = [];
        for (let rIdx = 0;rIdx < meta.rowEntries.length; rIdx += 1) {
          const cellEntries = [...meta.rowEntries[rIdx].cellCtrls.entries()];
          if (meta.optional && cellEntries.every(([, sm]) => String(sm.ctrl.value ?? "").trim() === "")) {
            continue;
          }
          const rowObj = {};
          let rowHasAny = false;
          for (const [subK, sm] of cellEntries) {
            const sRaw = String(sm.ctrl.value ?? "").trim();
            if (sRaw === "") {
              if (sm.required) {
                errBox.textContent = `${meta.label} 第 ${rIdx + 1} 行缺少必填项：${sm.label}`;
                errBox.style.display = "";
                return;
              }
              continue;
            }
            rowHasAny = true;
            if (sm.ftype === "integer") {
              const n = parseInt(sRaw, 10);
              if (Number.isNaN(n)) {
                errBox.textContent = `${meta.label} 第 ${rIdx + 1} 行「${sm.label}」必须填写整数`;
                errBox.style.display = "";
                return;
              }
              rowObj[subK] = n;
            } else if (sm.ftype === "decimal") {
              if (!DECIMAL_STR_RE.test(sRaw)) {
                errBox.textContent = `${meta.label} 第 ${rIdx + 1} 行「${sm.label}」必须填写合法数字`;
                errBox.style.display = "";
                return;
              }
              rowObj[subK] = sRaw;
            } else if (sm.ftype === "number") {
              const n = parseFloat(sRaw);
              if (Number.isNaN(n)) {
                errBox.textContent = `${meta.label} 第 ${rIdx + 1} 行「${sm.label}」必须填写数字`;
                errBox.style.display = "";
                return;
              }
              rowObj[subK] = n;
            } else {
              rowObj[subK] = sRaw;
            }
          }
          if (rowHasAny)
            arrOut.push(rowObj);
        }
        if (arrOut.length === 0 && meta.required) {
          errBox.textContent = `请至少填写一条「${meta.label}」`;
          errBox.style.display = "";
          return;
        }
        values[fname] = arrOut;
        continue;
      }
      if (meta.ftype === "boolean") {
        values[fname] = Boolean(meta.ctrl.checked);
        continue;
      }
      const rawStr = String(meta.ctrl.value ?? "").trim();
      if (rawStr === "") {
        if (meta.required) {
          errBox.textContent = `请填写必填项：${meta.label}`;
          errBox.style.display = "";
          return;
        }
        continue;
      }
      if (meta.ctrl.type === "datetime-local" && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?$/.test(rawStr)) {
        const localDt = new Date(rawStr);
        if (!Number.isNaN(localDt.getTime())) {
          const offMin = -localDt.getTimezoneOffset();
          const sign = offMin >= 0 ? "+" : "-";
          const absM = Math.abs(offMin);
          const hh = String(Math.floor(absM / 60)).padStart(2, "0");
          const mm = String(absM % 60).padStart(2, "0");
          const withSec = rawStr.length === 16 ? `${rawStr}:00` : rawStr;
          values[fname] = `${withSec}${sign}${hh}:${mm}`;
          continue;
        }
      }
      if (meta.ftype === "integer") {
        const parsed = parseInt(rawStr, 10);
        if (Number.isNaN(parsed)) {
          errBox.textContent = `${meta.label} 必须填写整数`;
          errBox.style.display = "";
          return;
        }
        values[fname] = parsed;
      } else if (meta.ftype === "decimal") {
        if (!DECIMAL_STR_RE.test(rawStr)) {
          errBox.textContent = `${meta.label} 必须填写合法数字`;
          errBox.style.display = "";
          return;
        }
        values[fname] = rawStr;
      } else if (meta.ftype === "number") {
        const parsed = parseFloat(rawStr);
        if (Number.isNaN(parsed)) {
          errBox.textContent = `${meta.label} 必须填写数字`;
          errBox.style.display = "";
          return;
        }
        values[fname] = parsed;
      } else if (meta.ftype === "object" || meta.ftype === "array") {
        try {
          values[fname] = JSON.parse(rawStr);
        } catch {
          errBox.textContent = `${meta.label} 格式不正确，请检查数据结构`;
          errBox.style.display = "";
          return;
        }
      } else {
        values[fname] = rawStr;
      }
    }
    const sid = sessionId || state.activeSessionId;
    if (readonly) {
      clearStaleReadonlyResult(state, null, values);
      const { service, operation } = splitServiceTarget(targetName);
      await invokeServerTool("call_readonly_service", { session_id: sid, service, operation, params: values, form_only: false }, `正在查询「${niceLabel}」...`);
    } else {
      await executeWriteAction({
        sessionId: sid,
        action: targetName,
        params: values,
        niceLabel,
        directCommit: !doPreviewOnly
      });
    }
  });
  return form;
}

// ../antigravity-openontology/ui/src/service_card.js
function renderServicePayloadWithCtx(ctx, body, card) {
  const { documentRef, state, el, clearNode, buildSchemaForm } = ctx;
  const p = card.payload || {};
  const phase = p.phase || "readonly_result";
  const sid = card.session_id || state.activeSessionId;
  const strip = el("div", "oo-item-top");
  const phaseCls = phase === "rejected" ? "oo-badge oo-badge-err" : phase === "dry_run_preview" ? "oo-badge oo-badge-warn" : "oo-badge oo-badge-service";
  strip.appendChild(el("span", phaseCls, phase === "rejected" ? "校验未通过" : PHASE_LABELS[phase] || phase));
  if (p.invariants_passed === true)
    strip.appendChild(el("span", "oo-badge oo-badge-live", "✓ 业务规则校验通过"));
  if (p.run_id && state.showDebugJson)
    strip.appendChild(el("span", "oo-badge oo-badge-mask", `流水号：${p.run_id}`));
  body.appendChild(strip);
  if (p.error) {
    const errBox = el("div", "oo-item oo-item-err");
    errBox.appendChild(el("strong", "", "提示："));
    errBox.appendChild(el("span", "", p.error.message || p.error.code || "请检查参数后重试"));
    body.appendChild(errBox);
  }
  const targetInfo = p.target || {};
  const targetName = String(targetInfo.name || card.title || "业务服务");
  const displayLabel = formatActionLabel(targetName, targetInfo.description);
  const isReadonly = Boolean(targetInfo.readonly || phase === "readonly_result");
  const reqConfirm = Boolean(p.requires_confirm || targetInfo.requires_confirm);
  const actStyle = targetInfo.style === "primary" || targetInfo.style === "danger" ? targetInfo.style : null;
  const svcStateLabels = p.state_labels && typeof p.state_labels === "object" ? p.state_labels : null;
  const rlsLocks = card.actor && card.actor.rls_tags && typeof card.actor.rls_tags === "object" ? card.actor.rls_tags : {};
  if (phase === "form") {
    body.appendChild(buildSchemaForm({
      sessionId: sid,
      targetName,
      displayLabel,
      readonly: isReadonly,
      inputSchema: p.input_schema,
      initialParams: p.params || {},
      lockedFields: rlsLocks,
      description: targetInfo.description || "",
      requiresConfirm: reqConfirm,
      actionStyle: actStyle,
      mode: card.mode || "live"
    }));
    return;
  }
  const hasParams = p.params && Object.keys(p.params).length > 0;
  const hasSchemaProps = p.input_schema && p.input_schema.properties && Object.keys(p.input_schema.properties).length > 0;
  if (phase === "rejected" && (hasParams || hasSchemaProps)) {
    body.appendChild(buildSchemaForm({
      sessionId: sid,
      targetName,
      displayLabel,
      readonly: isReadonly,
      inputSchema: p.input_schema,
      initialParams: p.params || {},
      lockedFields: rlsLocks,
      description: targetInfo.description || "",
      requiresConfirm: reqConfirm,
      actionStyle: actStyle,
      mode: card.mode || "live"
    }));
    return;
  }
  if (hasParams) {
    body.appendChild(el("div", "oo-sec-title", "已填参数"));
    const grid = el("div", "oo-grid");
    const schemaProps = p.input_schema && p.input_schema.properties || {};
    const svcActorLabels = p.actor_labels && typeof p.actor_labels === "object" ? p.actor_labels : {};
    for (const [k, v] of orderedParamEntries(p.params, p.input_schema)) {
      const kv = el("div", "oo-kv");
      const pDesc = schemaProps[k] && (schemaProps[k].description || schemaProps[k].title) || "";
      const kLbl = formatFieldLabel(k, pDesc);
      kv.appendChild(el("div", "oo-kv-k", kLbl));
      const chLbls = schemaProps[k] && schemaProps[k]["x-oo-choice-labels"] || svcStateLabels;
      const mappedActor = typeof v === "string" && Object.prototype.hasOwnProperty.call(svcActorLabels, v) ? String(svcActorLabels[v]) : null;
      const vTxt = mappedActor ? mappedActor : chLbls && typeof v === "string" && chLbls[v] ? String(chLbls[v]) : ENUM_VALUE_FIELDS.has(k) && typeof v === "string" ? formatStatus(v, svcStateLabels) : formatValue(v, k, kLbl);
      kv.appendChild(el("div", "oo-kv-v", vTxt));
      grid.appendChild(kv);
    }
    body.appendChild(grid);
  }
  const isPublicSvcCard = Boolean(card.actor && card.actor.role === "__public__");
  const retFieldLabels = p.return_field_labels && typeof p.return_field_labels === "object" ? p.return_field_labels : {};
  const retChoiceLabels = p.return_choice_labels && typeof p.return_choice_labels === "object" ? p.return_choice_labels : {};
  const formatReturnCell = (key, rawVal, fieldLbl) => {
    const fMap = retChoiceLabels[key];
    if (fMap && typeof rawVal === "string" && Object.prototype.hasOwnProperty.call(fMap, rawVal)) {
      return fMap[rawVal];
    }
    if (ENUM_VALUE_FIELDS.has(key) && typeof rawVal === "string") {
      return formatStatus(rawVal, svcStateLabels);
    }
    return formatValue(rawVal, key, fieldLbl || "");
  };
  if ((hasParams || hasSchemaProps) && p.phase !== "committed") {
    const editBar = el("div", "oo-actions");
    const editBtn = el("button", "oo-btn", "✎ 修改参数重试");
    editBtn.type = "button";
    const editHost = el("div", "oo-inline-form-host");
    let isOpen = false;
    editBtn.addEventListener("click", () => {
      isOpen = !isOpen;
      clearNode(editHost);
      if (isOpen) {
        const fEl = buildSchemaForm({
          sessionId: sid,
          targetName,
          displayLabel,
          readonly: isReadonly,
          inputSchema: p.input_schema,
          initialParams: p.params || {},
          lockedFields: rlsLocks,
          description: targetInfo.description || "",
          requiresConfirm: reqConfirm,
          mode: card.mode || "live",
          onClose: () => {
            isOpen = false;
            clearNode(editHost);
          }
        });
        editHost.appendChild(fEl);
        if (typeof fEl.scrollIntoView === "function")
          fEl.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }
    });
    editBar.appendChild(editBtn);
    body.appendChild(editBar);
    body.appendChild(editHost);
  }
  const stagedOutbox = Array.isArray(p.staged_outbox) ? p.staged_outbox : [];
  const syncRejectOutcomes = phase === "committed" ? stagedOutbox.map((ob) => ob && ob.outbox_result && typeof ob.outbox_result === "object" ? ob.outbox_result : null).filter((r) => r && (r.rejected || String(r.outcome || "").startsWith("rejected"))) : [];
  if (syncRejectOutcomes.length > 0 && !isPublicSvcCard) {
    for (const ro of syncRejectOutcomes) {
      const sumTxt = ro.summary || ro["处理结果"] || "对端明确拒收，已完成本地回滚/关单";
      body.appendChild(el("div", "oo-status-banner oo-status-err", `⚠ 同步联动回执：${sumTxt}`));
      const det = ro.details && typeof ro.details === "object" ? ro.details : ro;
      const detEntries = Object.entries(det).filter(([dk, dv]) => dv !== null && dv !== undefined && dv !== "" && !["outcome", "rejected", "summary", "details"].includes(dk));
      if (detEntries.length > 0) {
        body.appendChild(el("div", "oo-sec-title", "同步联动最终结果（账本真实终态）"));
        const rGrid = el("div", "oo-grid");
        for (const [dk, dv] of detEntries) {
          const kv = el("div", "oo-kv");
          const dLbl = retFieldLabels[dk] || formatFieldLabel(dk);
          kv.appendChild(el("div", "oo-kv-k", dLbl));
          kv.appendChild(el("div", "oo-kv-v", formatReturnCell(dk, dv, dLbl)));
          rGrid.appendChild(kv);
        }
        body.appendChild(rGrid);
      }
    }
  }
  if (p.return_value !== null && p.return_value !== undefined) {
    const retStart = body.children.length;
    body.appendChild(el("div", "oo-sec-title", syncRejectOutcomes.length > 0 ? "初始提交快照（已由上方同步联动结果冲正/更新）" : "执行结果"));
    if (Array.isArray(p.return_value) && p.return_value.length > 0 && p.return_value.every((it) => it && typeof it === "object" && !Array.isArray(it))) {
      const keys = Array.from(new Set(p.return_value.flatMap((it) => Object.keys(it))));
      const tbl = el("table", "oo-table");
      const thead = documentRef.createElement("thead");
      const trH = documentRef.createElement("tr");
      for (const k of keys) {
        const th = el("th", "", retFieldLabels[k] || formatFieldLabel(k));
        if (retFieldLabels[k])
          th.title = retFieldLabels[k];
        trH.appendChild(th);
      }
      thead.appendChild(trH);
      tbl.appendChild(thead);
      const tbody = documentRef.createElement("tbody");
      for (const row of p.return_value) {
        const tr = documentRef.createElement("tr");
        for (const k of keys) {
          tr.appendChild(el("td", "", formatReturnCell(k, row[k], retFieldLabels[k] || "")));
        }
        tbody.appendChild(tr);
      }
      tbl.appendChild(tbody);
      const wrapTbl = el("div", "oo-table-wrap");
      wrapTbl.appendChild(tbl);
      body.appendChild(wrapTbl);
    } else if (typeof p.return_value === "object" && !Array.isArray(p.return_value)) {
      const scalarEntries = [];
      const nestedObjEntries = [];
      const tableEntries = [];
      for (const [k, v] of Object.entries(p.return_value)) {
        if (Array.isArray(v) && v.length > 0 && v.every((it) => it && typeof it === "object" && !Array.isArray(it))) {
          tableEntries.push([k, v]);
        } else if (v && typeof v === "object" && !Array.isArray(v)) {
          nestedObjEntries.push([k, v]);
        } else {
          scalarEntries.push([k, v]);
        }
      }
      if (scalarEntries.length > 0) {
        const grid = el("div", "oo-grid");
        for (const [k, v] of scalarEntries) {
          const kv = el("div", "oo-kv");
          const lbl = retFieldLabels[k] || formatFieldLabel(k);
          const kEl = el("div", "oo-kv-k", lbl);
          if (lbl !== k)
            kEl.title = lbl;
          kv.appendChild(kEl);
          kv.appendChild(el("div", "oo-kv-v", formatReturnCell(k, v, lbl)));
          grid.appendChild(kv);
        }
        body.appendChild(grid);
      }
      for (const [ok, objVal] of nestedObjEntries) {
        const entries = Object.entries(objVal).filter(([, ov]) => ov !== null && ov !== undefined && ov !== "");
        if (entries.length === 0)
          continue;
        body.appendChild(el("div", "oo-sec-title", retFieldLabels[ok] || formatFieldLabel(ok)));
        const subGrid = el("div", "oo-grid");
        for (const [sk, sv] of entries) {
          const kv = el("div", "oo-kv");
          const sLbl = retFieldLabels[sk] || formatFieldLabel(sk);
          kv.appendChild(el("div", "oo-kv-k", sLbl));
          kv.appendChild(el("div", "oo-kv-v", formatReturnCell(sk, sv, sLbl)));
          subGrid.appendChild(kv);
        }
        body.appendChild(subGrid);
      }
      for (const [tk, rows] of tableEntries) {
        body.appendChild(el("div", "oo-sec-title", `${retFieldLabels[tk] || formatFieldLabel(tk)}（${rows.length} 条）`));
        const cols = Array.from(new Set(rows.flatMap((it) => Object.keys(it))));
        const tbl = el("table", "oo-table oo-table-related");
        const thead = documentRef.createElement("thead");
        const trH = documentRef.createElement("tr");
        for (const ck of cols)
          trH.appendChild(el("th", "", retFieldLabels[ck] || formatFieldLabel(ck)));
        thead.appendChild(trH);
        tbl.appendChild(thead);
        const tbody = documentRef.createElement("tbody");
        for (const row of rows) {
          const tr = documentRef.createElement("tr");
          for (const ck of cols)
            tr.appendChild(el("td", "", formatReturnCell(ck, row[ck], retFieldLabels[ck] || "")));
          tbody.appendChild(tr);
        }
        tbl.appendChild(tbody);
        const wrapTbl = el("div", "oo-table-wrap");
        wrapTbl.appendChild(tbl);
        body.appendChild(wrapTbl);
      }
    } else if (Array.isArray(p.return_value) && p.return_value.length === 0) {
      body.appendChild(el("div", "oo-kv", "当前暂无符合条件的记录"));
    } else {
      body.appendChild(el("div", "oo-kv", formatValue(p.return_value)));
    }
    for (let i = retStart;i < body.children.length; i += 1) {
      body.children[i].setAttribute("data-oo-readonly-result", "1");
    }
  }
  if (stagedOutbox.length > 0 && !isPublicSvcCard) {
    const isSandboxCommitted = card.mode === "sandbox" && phase === "committed";
    const isSandboxPreview = card.mode === "sandbox" && phase === "dry_run_preview";
    if (isSandboxCommitted) {
      body.appendChild(el("div", "oo-banner", `\uD83E\uDDEA 沙盘演练模式：已自动熔断 ${stagedOutbox.length} 条外部系统写指令，未向真实外部系统写入任何单据。`));
    } else if (isSandboxPreview) {
      body.appendChild(el("div", "oo-banner", `\uD83E\uDDEA 沙盘演练模式：确认提交后不会向真实外部系统写入，以下 ${stagedOutbox.length} 条外发指令将被自动熔断。`));
    }
    const obTitle = isSandboxPreview ? `\uD83E\uDDEA 沙盘预演 · 即将自动熔断的外部指令（${stagedOutbox.length} 条 · 不会外写）` : phase === "dry_run_preview" ? `⚠ 即将外发的外部系统指令（${stagedOutbox.length} 条）` : isSandboxCommitted ? `\uD83E\uDDEA 已熔断的外部系统指令（${stagedOutbox.length} 条 · 仅沙盘记录）` : `外部系统指令队列（${stagedOutbox.length} 条）`;
    body.appendChild(el("div", "oo-sec-title", obTitle));
    for (const ob of stagedOutbox) {
      const obBox = el("div", "oo-outbox-card");
      const obHead = el("div", "oo-item-top");
      const svcDisp = ob.service_label || ob.target || ob.service_name || "外部系统";
      const opDisp = ob.operation_label || ob.operation || "";
      obHead.appendChild(el("span", "oo-badge oo-badge-warn", svcDisp));
      if (opDisp)
        obHead.appendChild(el("strong", "", opDisp));
      const hasIdemHead = Boolean(ob.idempotency_key || ob.call_id);
      if (hasIdemHead)
        obHead.appendChild(el("span", "oo-badge", `防重编号：${ob.idempotency_key || ob.call_id}`));
      const obPill = resolveOutboxStatusPill(ob, isSandboxCommitted);
      if (obPill)
        obHead.appendChild(el("span", obPill.cls, obPill.text));
      obBox.appendChild(obHead);
      if (ob.params && typeof ob.params === "object" && Object.keys(ob.params).length > 0) {
        const obParamLabels = ob.param_labels && typeof ob.param_labels === "object" ? ob.param_labels : {};
        const kv = el("div", "oo-kv oo-kv-badges");
        for (const [pk, pv] of Object.entries(ob.params)) {
          if (pv === null || pv === undefined || pv === "")
            continue;
          if (hasIdemHead && pk === "idempotency_key")
            continue;
          const pLbl = formatFieldLabel(pk, obParamLabels[pk] || retFieldLabels[pk] || "");
          if (Array.isArray(pv) && pv.length > 0 && pv.every((x) => x && typeof x === "object")) {
            const lineStrs = pv.slice(0, 5).map((ln) => {
              const nameKey = Object.keys(ln).find((k) => /(?:^name$|_name$|^title$|^label$)/i.test(k));
              const name = nameKey && ln[nameKey] || Object.values(ln).find((v) => typeof v === "string" && v.trim()) || "明细";
              const q = ln.qty ?? ln.quantity ?? "";
              const up = ln.unit_price ?? ln.price ?? "";
              const amt = ln.line_amount ?? ln.amount ?? "";
              if (q !== "" && up !== "") {
                const obSym = resolveCurrencySymbol(ln.currency || ob.params.currency || "");
                return `${name} × ${q} @ ${obSym}${up}${amt !== "" ? ` = ${obSym}${amt}` : ""}`;
              }
              return Object.entries(ln).slice(0, 4).map(([lk, lv]) => `${formatFieldLabel(lk, obParamLabels[lk] || "")}:${lv}`).join(" ");
            });
            const more = pv.length > 5 ? ` 等共 ${pv.length} 行` : "";
            kv.appendChild(el("span", "oo-badge", `${pLbl}：${lineStrs.join("；")}${more}`));
          } else {
            kv.appendChild(el("span", "oo-badge", `${pLbl}：${formatReturnCell(pk, pv, pLbl)}`));
          }
        }
        if (kv.children.length > 0)
          obBox.appendChild(kv);
      }
      body.appendChild(obBox);
    }
  }
  const disp = Array.isArray(p.dispatched) ? p.dispatched : [];
  const roleLabels = p.role_labels && typeof p.role_labels === "object" ? p.role_labels : {};
  if (disp.length > 0 && !isPublicSvcCard) {
    body.appendChild(el("div", "oo-sec-title", `自动派发与下游执行状态（${disp.length}）`));
    for (const d of disp) {
      const wiSt = d.work_item_status || d.status || "";
      const stLabel = wiSt ? ` · ${formatStatus(wiSt)}` : "";
      const resSuffix = d.resolution ? `（${d.resolution}）` : "";
      const tgtDisp = formatRoleLabel(d.to_target, roleLabels);
      body.appendChild(el("div", "oo-kv", `${d.item_id} → 「${tgtDisp}」${stLabel}${resSuffix}`));
    }
  }
  const diffs = Array.isArray(p.diffs) ? p.diffs : [];
  if (diffs.length > 0 && !isPublicSvcCard) {
    body.appendChild(el("div", "oo-sec-title", `变动明细（${diffs.length} 项）`));
    const tbl = el("table", "oo-table oo-table-diff");
    const thead = documentRef.createElement("thead");
    const trH = documentRef.createElement("tr");
    for (const h of ["操作", "对象", "字段", "变更前 → 变更后"])
      trH.appendChild(el("th", "", h));
    thead.appendChild(trH);
    tbl.appendChild(thead);
    const tbody = documentRef.createElement("tbody");
    for (const d of diffs) {
      const changes = Array.isArray(d.changes) && d.changes.length > 0 ? d.changes : [{ field: "—", before: null, after: null, masked: false }];
      for (const ch of changes) {
        const tr = documentRef.createElement("tr");
        tr.appendChild(el("td", "", DIFF_OP_LABELS[d.op] || d.op || "修改"));
        const dispObjType = formatEntityLabel(d.entity_type, { [d.entity_type]: d.entity_label });
        tr.appendChild(el("td", "oo-cell-wrap", `${dispObjType} · ${d.entity_id}`));
        const dispField = formatFieldLabel(ch.field, ch.label);
        const tdField = el("td", "", ch.masked ? `\uD83D\uDD12 ${dispField}` : dispField);
        if (ch.field && dispField !== ch.field)
          tdField.title = ch.field;
        tr.appendChild(tdField);
        const tdVal = el("td", "oo-cell-wrap oo-diff-cell");
        const dStateLabels = d.state_labels && typeof d.state_labels === "object" && Object.keys(d.state_labels).length > 0 ? d.state_labels : svcStateLabels;
        const dFieldChoices = d.choice_labels && d.choice_labels[ch.field] ? d.choice_labels[ch.field] : null;
        const svcActorLabels = p.actor_labels && typeof p.actor_labels === "object" ? p.actor_labels : {};
        const fmtDiffVal = (raw) => {
          if (dFieldChoices && raw !== null && raw !== undefined && dFieldChoices[String(raw)]) {
            return String(dFieldChoices[String(raw)]);
          }
          if (ch.field === "status")
            return formatStatus(raw, dStateLabels);
          if (typeof raw === "string" && raw) {
            if (ch.field === "from_role" || ch.field === "reply_role" || ch.field === "to_target") {
              return formatRoleLabel(raw, roleLabels);
            }
            if (Object.prototype.hasOwnProperty.call(svcActorLabels, raw)) {
              return String(svcActorLabels[raw]);
            }
            if (/^(?:human|organ|agent_ext|mailbox|m0):/.test(raw)) {
              return formatRoleLabel(raw.split(":")[1] || raw, roleLabels);
            }
          }
          return formatValue(raw, ch.field, dispField);
        };
        const beforeStr = fmtDiffVal(ch.before);
        const afterStr = fmtDiffVal(ch.after);
        if (d.op === "CREATE") {
          tdVal.appendChild(el("span", "oo-diff-add", afterStr));
        } else if (d.op === "DELETE") {
          tdVal.appendChild(el("span", "oo-diff-del", beforeStr));
        } else {
          tdVal.appendChild(el("span", "oo-diff-del", beforeStr));
          tdVal.appendChild(el("span", "oo-diff-arrow", "→"));
          tdVal.appendChild(el("span", "oo-diff-add", afterStr));
        }
        tr.appendChild(tdVal);
        tbody.appendChild(tr);
      }
    }
    tbl.appendChild(tbody);
    const diffWrap = el("div", "oo-table-wrap");
    diffWrap.appendChild(tbl);
    body.appendChild(diffWrap);
  }
}

// ../antigravity-openontology/ui/src/enterprise_tools.js
function _base64ToBytes(b64) {
  if (typeof atob === "function") {
    const bin = atob(b64);
    const out = new Uint8Array(bin.length);
    for (let i = 0;i < bin.length; i += 1)
      out[i] = bin.charCodeAt(i);
    return out;
  }
  if (typeof Buffer !== "undefined") {
    return new Uint8Array(Buffer.from(b64, "base64"));
  }
  return new Uint8Array(0);
}
function _triggerBrowserDownload(doc, filename, mimeType, base64Data) {
  if (typeof Blob === "undefined" || typeof URL === "undefined" || typeof URL.createObjectURL !== "function") {
    return false;
  }
  const bytes = _base64ToBytes(base64Data);
  const blob = new Blob([bytes], { type: mimeType || "application/octet-stream" });
  const url = URL.createObjectURL(blob);
  const a = doc.createElement("a");
  a.href = url;
  a.download = filename || "download.bin";
  a.style.display = "none";
  if (doc.body && typeof doc.body.appendChild === "function")
    doc.body.appendChild(a);
  if (typeof a.click === "function")
    a.click();
  if (typeof a.remove === "function")
    a.remove();
  if (typeof setTimeout === "function")
    setTimeout(() => URL.revokeObjectURL(url), 1500);
  return true;
}
function _fileToBase64(file) {
  return new Promise((resolve, reject) => {
    if (typeof FileReader !== "undefined") {
      const reader = new FileReader;
      reader.onload = () => {
        const res = String(reader.result || "");
        const idx = res.indexOf(",");
        resolve(idx >= 0 ? res.slice(idx + 1) : res);
      };
      reader.onerror = () => reject(new Error("读取本地文件失败"));
      reader.readAsDataURL(file);
      return;
    }
    if (file && typeof file.text === "function") {
      file.text().then((t) => {
        resolve(typeof Buffer !== "undefined" ? Buffer.from(t, "utf8").toString("base64") : "");
      }, reject);
      return;
    }
    reject(new Error("当前环境不支持读取本地文件"));
  });
}
function _formatFileSize(sizeBytes) {
  const n = Number(sizeBytes || 0);
  if (!Number.isFinite(n) || n <= 0)
    return "";
  if (n >= 1024 * 1024)
    return `${(n / (1024 * 1024)).toFixed(1)} MB`;
  if (n >= 1024)
    return `${Math.max(1, Math.round(n / 1024))} KB`;
  return `${n} B`;
}
function isAttachmentRefObj(val) {
  return Boolean(val && typeof val === "object" && !Array.isArray(val) && typeof val.attachment_id === "string" && val.attachment_id.trim() !== "" && typeof val.filename === "string");
}
function createAttachmentInputWithCtx(ctx, { fname, fieldTitle, initialValue, disabled, sessionId }) {
  const { documentRef, el, bridge, setBanner } = ctx;
  const wrap = el("div", "oo-att-box");
  wrap.setAttribute("data-oo-attachment-input", fname);
  let currentRef = isAttachmentRefObj(initialValue) ? { ...initialValue } : null;
  const statusRow = el("div", "oo-att-status");
  const previewRow = el("div", "oo-att-preview");
  const pickerRow = el("div", "oo-file-picker");
  const fileInp = el("input", "oo-att-file oo-sr-file-input");
  fileInp.type = "file";
  fileInp.accept = ".png,.jpg,.jpeg,.webp,.pdf,.csv,.xlsx,.txt";
  fileInp.disabled = Boolean(disabled);
  fileInp.setAttribute("data-oo-att-file", fname);
  const pickBtn = el("button", "oo-btn oo-btn-xs", "\uD83D\uDCCE 选择上传文件");
  pickBtn.type = "button";
  pickBtn.disabled = Boolean(disabled);
  pickBtn.addEventListener("click", () => {
    if (!disabled && typeof fileInp.click === "function")
      fileInp.click();
  });
  pickerRow.append(pickBtn, fileInp);
  const renderState = () => {
    statusRow.textContent = "";
    previewRow.textContent = "";
    if (currentRef) {
      const sz = _formatFileSize(currentRef.size_bytes);
      const badge = el("span", "oo-badge oo-badge-ok", `\uD83D\uDCCE ${currentRef.filename}${sz ? ` · ${sz}` : ""}`);
      statusRow.appendChild(badge);
      if (!disabled) {
        const clr = el("button", "oo-btn oo-btn-xs", "移除");
        clr.type = "button";
        clr.addEventListener("click", () => {
          currentRef = null;
          fileInp.value = "";
          renderState();
        });
        statusRow.appendChild(clr);
      }
    } else {
      statusRow.appendChild(el("span", "oo-att-hint", `支持 PNG/JPG/WebP 图片、PDF 或 CSV/Excel 表格（上限 10MB）`));
    }
  };
  fileInp.addEventListener("change", async () => {
    const file = fileInp.files && fileInp.files[0];
    if (!file)
      return;
    if (ctx.state)
      ctx.state.isFormDirty = true;
    statusRow.textContent = `正在上传 ${file.name}...`;
    try {
      const b64 = await _fileToBase64(file);
      const rawRes = await bridge.callServerTool({
        name: "world_ops",
        arguments: {
          session_id: sessionId,
          op: "upload_attachment",
          filename: file.name,
          content_base64: b64,
          content_type: file.type || ""
        }
      });
      const parsed = extractToolPayload(rawRes);
      if (!parsed || parsed.ok === false || !parsed.data || !parsed.data.attachment) {
        const msg = parsed && parsed.message || "附件上传失败";
        statusRow.textContent = "";
        statusRow.appendChild(el("span", "oo-badge oo-badge-err", `⚠ ${msg}`));
        if (typeof setBanner === "function")
          setBanner(`附件上传失败：${msg}`, true);
        return;
      }
      currentRef = parsed.data.attachment;
      renderState();
      if (String(currentRef.content_type || "").startsWith("image/")) {
        const img = documentRef.createElement("img");
        img.className = "oo-att-thumb";
        img.alt = currentRef.filename;
        img.src = `data:${currentRef.content_type};base64,${b64}`;
        previewRow.appendChild(img);
      }
      if (typeof setBanner === "function")
        setBanner(`已上传附件：${currentRef.filename}`, false);
    } catch (err) {
      statusRow.textContent = "";
      statusRow.appendChild(el("span", "oo-badge oo-badge-err", `⚠ ${err && err.message ? err.message : "上传失败"}`));
    }
  });
  renderState();
  wrap.append(pickerRow, statusRow, previewRow);
  return {
    node: wrap,
    getValue: () => currentRef ? { ...currentRef } : null,
    setValue: (refObj) => {
      currentRef = isAttachmentRefObj(refObj) ? { ...refObj } : null;
      renderState();
    }
  };
}
function renderAttachmentChipWithCtx(ctx, refObj, sessionId) {
  const { documentRef, root, el, bridge, setBanner } = ctx;
  const isImg = String(refObj.content_type || "").startsWith("image/");
  const icon = isImg ? "\uD83D\uDDBC" : String(refObj.content_type || "") === "application/pdf" ? "\uD83D\uDCC4" : "\uD83D\uDCCE";
  const sz = _formatFileSize(refObj.size_bytes);
  const btn = el("button", "oo-btn oo-btn-xs oo-att-chip", `${icon} ${refObj.filename}${sz ? ` (${sz})` : ""}`);
  btn.type = "button";
  btn.setAttribute("data-oo-attachment-id", refObj.attachment_id);
  btn.title = `点击预览或下载附件：${refObj.filename}`;
  btn.addEventListener("click", async (ev) => {
    if (ev && typeof ev.stopPropagation === "function")
      ev.stopPropagation();
    try {
      const rawRes = await bridge.callServerTool({
        name: "world_ops",
        arguments: {
          session_id: sessionId,
          op: "get_attachment",
          attachment_id: refObj.attachment_id
        }
      });
      const parsed = extractToolPayload(rawRes);
      if (!parsed || parsed.ok === false || !parsed.data) {
        if (typeof setBanner === "function")
          setBanner(parsed && parsed.message || "无法读取附件", true);
        return;
      }
      const d = parsed.data;
      const mime = String(d.content_type || "application/octet-stream");
      if (mime.startsWith("image/")) {
        const modal = el("div", "oo-att-modal");
        modal.setAttribute("data-oo-att-preview-modal", refObj.attachment_id);
        const box = el("div", "oo-att-modal-box");
        const head = el("div", "oo-item-top");
        head.appendChild(el("strong", "", d.filename || refObj.filename));
        const dlBtn = el("button", "oo-btn oo-btn-xs oo-btn-primary", "⬇ 下载原图");
        dlBtn.type = "button";
        dlBtn.addEventListener("click", () => _triggerBrowserDownload(documentRef, d.filename, mime, d.content_base64));
        const closeBtn = el("button", "oo-btn oo-btn-xs", "关闭");
        closeBtn.type = "button";
        closeBtn.addEventListener("click", () => modal.remove());
        head.append(dlBtn, closeBtn);
        const img = documentRef.createElement("img");
        img.className = "oo-att-modal-img";
        img.alt = d.filename || refObj.filename;
        img.src = `data:${mime};base64,${d.content_base64}`;
        box.append(head, img);
        modal.appendChild(box);
        root.appendChild(modal);
      } else {
        _triggerBrowserDownload(documentRef, d.filename || refObj.filename, mime, d.content_base64);
        if (typeof setBanner === "function")
          setBanner(`已下载附件：${d.filename || refObj.filename}`, false);
      }
    } catch (err) {
      if (typeof setBanner === "function")
        setBanner(`读取附件失败：${err && err.message ? err.message : err}`, true);
    }
  });
  return btn;
}
function mountTableExportImportBar(ctx, hostEl, card, { requeryTable }) {
  const { documentRef, el, bridge, setBanner } = ctx;
  const p = card.payload || {};
  const isPublic = Boolean(card.actor && card.actor.role === "__public__");
  const entityName = p.entity_type || p.entity;
  if (isPublic || !entityName)
    return;
  const sid = card.session_id || ctx.state.activeSessionId;
  const bar = el("div", "oo-enterprise-bar");
  bar.setAttribute("data-oo-enterprise-table-bar", entityName);
  const runExport = async (fmt) => {
    try {
      const rawRes = await bridge.callServerTool({
        name: "world_ops",
        arguments: {
          session_id: sid,
          op: "export_tabular",
          entity: entityName,
          format: fmt,
          where: p.applied_filters && typeof p.applied_filters === "object" ? p.applied_filters : undefined
        }
      });
      const parsed = extractToolPayload(rawRes);
      if (!parsed || parsed.ok === false || !parsed.data) {
        if (typeof setBanner === "function")
          setBanner(parsed && parsed.message || "导出失败", true);
        return;
      }
      const d = parsed.data;
      _triggerBrowserDownload(documentRef, d.filename, d.mime_type, d.content_base64);
      if (typeof setBanner === "function") {
        setBanner(`已导出 ${d.row_count} 条记录（${d.filename}，已按权限自动脱敏）`, false);
      }
    } catch (err) {
      if (typeof setBanner === "function")
        setBanner(`导出失败：${err && err.message ? err.message : err}`, true);
    }
  };
  const csvBtn = el("button", "oo-btn oo-btn-xs", "⬇ 导出 CSV");
  csvBtn.type = "button";
  csvBtn.setAttribute("data-oo-export-csv", entityName);
  csvBtn.addEventListener("click", () => runExport("csv"));
  const xlsxBtn = el("button", "oo-btn oo-btn-xs", "⬇ 导出 Excel");
  xlsxBtn.type = "button";
  xlsxBtn.setAttribute("data-oo-export-xlsx", entityName);
  xlsxBtn.addEventListener("click", () => runExport("xlsx"));
  bar.append(csvBtn, xlsxBtn);
  const createOps = Array.isArray(p.create_actions) ? p.create_actions.map((a) => a ? { ...a, _opName: a.action || a.name || "" } : null).filter((a) => a && a._opName) : [];
  let importDrawer = null;
  if (createOps.length > 0) {
    const impBtn = el("button", "oo-btn oo-btn-xs", "⬆ 批量导入");
    impBtn.type = "button";
    impBtn.setAttribute("data-oo-import-open", entityName);
    importDrawer = el("div", "oo-import-drawer");
    importDrawer.style.display = "none";
    importDrawer.setAttribute("data-oo-import-drawer", entityName);
    let selectedB64 = "";
    let selectedName = "";
    let lastPreviewOk = false;
    const head = el("div", "oo-item-top");
    head.appendChild(el("strong", "", `批量导入（支持 CSV / Excel .xlsx，全量走业务红线校验）`));
    const closeImp = el("button", "oo-btn oo-btn-xs", "收起");
    closeImp.type = "button";
    closeImp.addEventListener("click", () => {
      importDrawer.style.display = "none";
    });
    head.appendChild(closeImp);
    const ctrlRow = el("div", "oo-actions");
    const actSel = el("select", "oo-input");
    for (const op of createOps) {
      const o = el("option", "", op.label || formatActionLabel(op._opName, op.description));
      o.value = op._opName;
      actSel.appendChild(o);
    }
    if (createOps.length > 0)
      actSel.value = createOps[0]._opName;
    const filePickerWrap = el("span", "oo-file-picker");
    const fileInp = el("input", "oo-input oo-sr-file-input");
    fileInp.type = "file";
    fileInp.accept = ".csv,.xlsx";
    fileInp.setAttribute("data-oo-import-file", entityName);
    const pickFileBtn = el("button", "oo-btn oo-btn-xs", "\uD83D\uDCC2 选择表格文件");
    pickFileBtn.type = "button";
    pickFileBtn.addEventListener("click", () => {
      if (typeof fileInp.click === "function")
        fileInp.click();
    });
    const pickedNameSpan = el("span", "oo-att-hint", "未选择文件");
    filePickerWrap.append(pickFileBtn, pickedNameSpan, fileInp);
    const tplBtn = el("button", "oo-btn oo-btn-xs", "\uD83D\uDCC4 下载导入模板");
    tplBtn.type = "button";
    tplBtn.setAttribute("data-oo-import-template", entityName);
    tplBtn.addEventListener("click", async () => {
      try {
        const rawRes = await bridge.callServerTool({
          name: "world_ops",
          arguments: {
            session_id: sid,
            op: "import_template",
            action: actSel.value
          }
        });
        const parsed = extractToolPayload(rawRes);
        if (!parsed || parsed.ok === false || !parsed.data || !parsed.data.content_base64) {
          resultBox.textContent = "";
          resultBox.appendChild(el("div", "oo-item oo-item-err", parsed && parsed.message || "下载导入模板失败"));
          return;
        }
        const d = parsed.data;
        _triggerBrowserDownload(documentRef, d.filename, d.mime_type, d.content_base64);
        const cols = Array.isArray(d.columns) ? d.columns : [];
        const reqCols = cols.filter((c) => c && c.required).map((c) => c.label);
        const autoCols = cols.filter((c) => c && c.auto_generated).map((c) => c.label);
        const tipParts = [`已下载标准导入模板：${d.filename}`];
        if (reqCols.length > 0)
          tipParts.push(`必填列：${reqCols.join("、")}`);
        if (autoCols.length > 0)
          tipParts.push(`自动编号列（留空自动顺延）：${autoCols.join("、")}`);
        resultBox.textContent = "";
        resultBox.appendChild(el("div", "oo-kv", tipParts.join("；")));
      } catch (err) {
        resultBox.textContent = "";
        resultBox.appendChild(el("div", "oo-item oo-item-err", `下载导入模板失败：${err && err.message ? err.message : err}`));
      }
    });
    const previewBtn = el("button", "oo-btn oo-btn-primary oo-btn-xs", "1. 预演校验");
    previewBtn.type = "button";
    previewBtn.setAttribute("data-oo-import-preview", entityName);
    const commitBtn = el("button", "oo-btn oo-btn-xs", "2. 确认原子导入");
    commitBtn.type = "button";
    commitBtn.disabled = true;
    commitBtn.setAttribute("data-oo-import-commit", entityName);
    const resultBox = el("div", "oo-import-result");
    const tipLine = el("div", "oo-att-hint", "提示：支持直接上传本页导出的中文表头表格或下载标准模板；自动发号列留空即可顺延编号，校验未通过时整批回滚零脏账。");
    fileInp.addEventListener("change", async () => {
      const f = fileInp.files && fileInp.files[0];
      lastPreviewOk = false;
      commitBtn.disabled = true;
      resultBox.textContent = "";
      if (!f) {
        selectedB64 = "";
        selectedName = "";
        pickedNameSpan.textContent = "未选择文件";
        return;
      }
      selectedName = f.name;
      pickedNameSpan.textContent = f.name;
      selectedB64 = await _fileToBase64(f);
      resultBox.appendChild(el("div", "oo-kv", `已选择文件：${f.name}，请点击「1. 预演校验」。`));
    });
    const runImport = async (isDryRun) => {
      if (!selectedB64) {
        resultBox.textContent = "";
        resultBox.appendChild(el("div", "oo-item oo-item-err", "请先选择要导入的 CSV 或 Excel (.xlsx) 文件"));
        return;
      }
      const rawRes = await bridge.callServerTool({
        name: "world_ops",
        arguments: {
          session_id: sid,
          op: "import_tabular",
          action: actSel.value,
          filename: selectedName || "import.csv",
          content_base64: selectedB64,
          dry_run: isDryRun,
          atomic: true
        }
      });
      const parsed = extractToolPayload(rawRes);
      resultBox.textContent = "";
      if (!parsed || parsed.ok === false || !parsed.data) {
        resultBox.appendChild(el("div", "oo-item oo-item-err", parsed && parsed.message || "批量导入执行失败"));
        return;
      }
      const rep = parsed.data;
      const summaryCls = rep.failed > 0 ? "oo-status-banner oo-status-err" : "oo-status-banner";
      const verb = isDryRun ? "预演完成" : rep.committed ? "导入成功" : "已全部回滚";
      resultBox.appendChild(el("div", summaryCls, `${verb}：共 ${rep.total} 行 · 通过 ${rep.succeeded} 行 · 失败 ${rep.failed} 行`));
      const rowsList = Array.isArray(rep.rows) ? rep.rows.slice(0, 20) : [];
      for (const rr of rowsList) {
        const line = el("div", rr.ok ? "oo-kv" : "oo-item oo-item-err");
        line.textContent = rr.ok ? `✅ 第 ${rr.row_num} 行：校验通过` : `❌ 第 ${rr.row_num} 行：${rr.error_message || rr.error_code || "校验失败"}`;
        resultBox.appendChild(line);
      }
      if (isDryRun) {
        lastPreviewOk = rep.total > 0 && rep.failed === 0;
        commitBtn.disabled = !lastPreviewOk;
        if (lastPreviewOk)
          commitBtn.className = "oo-btn oo-btn-primary oo-btn-xs";
      } else if (rep.committed) {
        commitBtn.disabled = true;
        if (ctx.state)
          ingestRoleDashboardMeta(ctx.state, parsed);
        if (typeof setBanner === "function")
          setBanner(`批量导入完成：成功写入 ${rep.succeeded} 条记录`, false);
        if (typeof requeryTable === "function")
          requeryTable({ offset: 0 });
      }
    };
    previewBtn.addEventListener("click", () => runImport(true));
    commitBtn.addEventListener("click", () => runImport(false));
    if (createOps.length > 1)
      ctrlRow.appendChild(actSel);
    ctrlRow.append(tplBtn, filePickerWrap, previewBtn, commitBtn);
    importDrawer.append(head, tipLine, ctrlRow, resultBox);
    impBtn.addEventListener("click", () => {
      importDrawer.style.display = importDrawer.style.display === "none" ? "" : "none";
    });
    bar.appendChild(impBtn);
  }
  hostEl.appendChild(bar);
  if (importDrawer)
    hostEl.appendChild(importDrawer);
}
function mountEntityPrintButton(ctx, hostEl, card) {
  const { documentRef, root, el, bridge, setBanner } = ctx;
  const p = card.payload || {};
  const isPublic = Boolean(card.actor && card.actor.role === "__public__");
  if (isPublic || p.view !== "detail" || !p.entity_type || p.primary_key === undefined || p.primary_key === null) {
    return;
  }
  const sid = card.session_id || ctx.state.activeSessionId;
  const bar = el("div", "oo-enterprise-bar oo-enterprise-bar-detail");
  const printBtn = el("button", "oo-btn oo-btn-xs", "\uD83D\uDDA8 打印 / 导出 PDF");
  printBtn.type = "button";
  printBtn.setAttribute("data-oo-print-doc", `${p.entity_type}:${p.primary_key}`);
  printBtn.addEventListener("click", async () => {
    try {
      const rawRes = await bridge.callServerTool({
        name: "world_ops",
        arguments: {
          session_id: sid,
          op: "render_print_doc",
          entity: p.entity_type,
          pk: p.primary_key
        }
      });
      const parsed = extractToolPayload(rawRes);
      if (!parsed || parsed.ok === false || !parsed.data || !parsed.data.html) {
        if (typeof setBanner === "function")
          setBanner(parsed && parsed.message || "生成打印单据失败", true);
        return;
      }
      const htmlStr = String(parsed.data.html);
      if (typeof setBanner === "function")
        setBanner(`已生成可打印单据：${parsed.data.title || p.primary_key}`, false);
      const modal = el("div", "oo-att-modal");
      modal.setAttribute("data-oo-print-modal", String(p.primary_key));
      const box = el("div", "oo-att-modal-box");
      const head = el("div", "oo-item-top");
      head.appendChild(el("strong", "", `打印单据预览 · ${parsed.data.title || p.primary_key}`));
      const iframe = documentRef.createElement("iframe");
      iframe.className = "oo-print-iframe";
      iframe.setAttribute("srcdoc", htmlStr);
      const actGroup = el("div", "oo-actions oo-actions-inline");
      const doPrintBtn = el("button", "oo-btn oo-btn-xs oo-btn-primary", "\uD83D\uDDA8 立即打印 / 另存 PDF");
      doPrintBtn.type = "button";
      doPrintBtn.addEventListener("click", () => {
        try {
          if (iframe.contentWindow && typeof iframe.contentWindow.print === "function") {
            iframe.contentWindow.focus();
            iframe.contentWindow.print();
          }
        } catch {
          if (typeof setBanner === "function")
            setBanner("请点击右侧下载打印页后用浏览器打印", false);
        }
      });
      const dlBtn = el("button", "oo-btn oo-btn-xs", "⬇ 下载打印页");
      dlBtn.type = "button";
      dlBtn.addEventListener("click", () => {
        const b64 = typeof btoa === "function" ? btoa(unescape(encodeURIComponent(htmlStr))) : typeof Buffer !== "undefined" ? Buffer.from(htmlStr, "utf8").toString("base64") : "";
        _triggerBrowserDownload(documentRef, `${p.entity_type}_${p.primary_key}.html`, "text/html; charset=utf-8", b64);
      });
      const closeBtn = el("button", "oo-btn oo-btn-xs", "关闭");
      closeBtn.type = "button";
      closeBtn.addEventListener("click", () => modal.remove());
      actGroup.append(doPrintBtn, dlBtn, closeBtn);
      head.append(actGroup);
      box.append(head, iframe);
      modal.appendChild(box);
      root.appendChild(modal);
    } catch (err) {
      if (typeof setBanner === "function")
        setBanner(`打印预览失败：${err && err.message ? err.message : err}`, true);
    }
  });
  bar.appendChild(printBtn);
  hostEl.appendChild(bar);
}

// ../antigravity-openontology/ui/src/memory_drawer.js
var DOC_KIND_ZH = {
  policy: "制度规范",
  sop: "操作手册",
  playbook: "实操剧本",
  reference: "参考资料",
  faq: "公开问答"
};
var TIER_ZH = {
  L1_OPERATIONAL: "操作级",
  L2_CONSTITUTIONAL: "宪法级"
};
var OUTCOME_ZH = {
  ANTI_PATTERN: { text: "踩坑反例", cls: "oo-pill oo-pill-err" },
  PRECEDENT: { text: "正面判例", cls: "oo-pill oo-pill-ok" },
  OBSERVATION: { text: "边缘观察", cls: "oo-pill oo-pill-info" }
};
var DOC_STATUS_ZH = {
  DRAFT: { text: "草稿", cls: "oo-pill oo-pill-warn" },
  PUBLISHED: { text: "已生效", cls: "oo-pill oo-pill-ok" },
  SUPERSEDED: { text: "已废止", cls: "oo-pill" }
};
function createMemoryCallbacks({ state, bridge, extractToolPayload: extractToolPayload2, render }) {
  const ensureMemUi = () => {
    const sid = state.currentCard && state.currentCard.session_id || state.activeSessionId || "";
    if (!state._memoryUi || state._memoryUi.sessionId !== sid) {
      state._memoryUi = {
        sessionId: sid,
        tab: "sop",
        docQuery: "",
        docKind: "",
        includeDrafts: false,
        docsLoading: false,
        docsList: null,
        activeDoc: null,
        docError: "",
        caseQuery: "",
        caseOutcome: "",
        casesLoading: false,
        casesList: null,
        caseError: "",
        showDraftForm: false,
        draftSlug: "",
        draftTitle: "",
        draftKind: "sop",
        draftSummary: "",
        draftContent: "",
        draftAudience: "*",
        draftMandatory: true,
        submitting: false
      };
    }
    return state._memoryUi;
  };
  const _callWorldOps = async (args) => {
    const sid = state.currentCard && state.currentCard.session_id || state.activeSessionId || "";
    if (!sid)
      throw new Error("当前缺少活跃工作台会话");
    const raw = await bridge.callServerTool({
      name: "world_ops",
      arguments: { session_id: sid, ...args, ui_initiated: true }
    });
    const parsed = extractToolPayload2(raw);
    if (parsed.error)
      throw new Error(parsed.error.message || parsed.error.code || "请求失败");
    return parsed.data || {};
  };
  const loadDocs = async () => {
    const ui = ensureMemUi();
    ui.docsLoading = true;
    ui.docError = "";
    render();
    try {
      const data = await _callWorldOps({
        op: "list_memory_docs",
        query: ui.docQuery || undefined,
        doc_kind: ui.docKind || undefined,
        include_drafts: Boolean(ui.includeDrafts),
        limit: 40
      });
      ui.docsList = Array.isArray(data.docs) ? data.docs : [];
    } catch (err) {
      ui.docError = String(err && err.message || err || "无法加载规范文档");
    } finally {
      ui.docsLoading = false;
      render();
    }
  };
  const readDoc = async (docIdOrSlug) => {
    const ui = ensureMemUi();
    ui.docsLoading = true;
    ui.docError = "";
    ui.tab = "docs";
    render();
    try {
      const data = await _callWorldOps({
        op: "read_memory_doc",
        doc_id_or_slug: String(docIdOrSlug || "")
      });
      ui.activeDoc = data.doc || null;
    } catch (err) {
      ui.docError = String(err && err.message || err || "无法读取规范全文");
    } finally {
      ui.docsLoading = false;
      render();
    }
  };
  const loadCases = async () => {
    const ui = ensureMemUi();
    ui.casesLoading = true;
    ui.caseError = "";
    render();
    try {
      const data = await _callWorldOps({
        op: "search_episode_cases",
        query: ui.caseQuery || undefined,
        outcome_kind: ui.caseOutcome || undefined,
        limit: 20
      });
      ui.casesList = Array.isArray(data.cases) ? data.cases : [];
    } catch (err) {
      ui.caseError = String(err && err.message || err || "无法加载历史判例");
    } finally {
      ui.casesLoading = false;
      render();
    }
  };
  const createDraftDoc = async () => {
    const ui = ensureMemUi();
    const sid = state.currentCard && state.currentCard.session_id || state.activeSessionId || "";
    if (!sid)
      return;
    if (!ui.draftSlug.trim() || !ui.draftTitle.trim()) {
      ui.docError = "请填写规范标识（slug）与标题";
      render();
      return;
    }
    ui.submitting = true;
    ui.docError = "";
    render();
    try {
      const raw = await bridge.callServerTool({
        name: "invoke_action",
        arguments: {
          session_id: sid,
          action: "KnowledgeDoc.create_draft",
          params: {
            slug: ui.draftSlug.trim(),
            title: ui.draftTitle.trim(),
            doc_kind: ui.draftKind || "sop",
            summary: ui.draftSummary.trim(),
            content_md: ui.draftContent,
            audience_roles: ui.draftAudience.trim() || "*",
            mandatory_on_dock: Boolean(ui.draftMandatory)
          },
          ui_initiated: true
        }
      });
      const parsed = extractToolPayload2(raw);
      if (parsed.error)
        throw new Error(parsed.error.message || "创建规范草稿失败");
      ui.showDraftForm = false;
      ui.draftSlug = "";
      ui.draftTitle = "";
      ui.draftSummary = "";
      ui.draftContent = "";
      ui.includeDrafts = true;
      await loadDocs();
    } catch (err) {
      ui.docError = String(err && err.message || err || "创建规范草稿失败");
    } finally {
      ui.submitting = false;
      render();
    }
  };
  const publishDoc = async (docId) => {
    const ui = ensureMemUi();
    const sid = state.currentCard && state.currentCard.session_id || state.activeSessionId || "";
    if (!sid || !docId)
      return;
    ui.submitting = true;
    ui.docError = "";
    render();
    try {
      const raw = await bridge.callServerTool({
        name: "invoke_action",
        arguments: {
          session_id: sid,
          action: "KnowledgeDoc.publish",
          params: { doc_id: docId },
          ui_initiated: true
        }
      });
      const parsed = extractToolPayload2(raw);
      if (parsed.error)
        throw new Error(parsed.error.message || "发布规范失败");
      ui.activeDoc = null;
      await loadDocs();
    } catch (err) {
      ui.docError = String(err && err.message || err || "发布规范失败");
    } finally {
      ui.submitting = false;
      render();
    }
  };
  return { ensureMemUi, loadDocs, readDoc, loadCases, createDraftDoc, publishDoc, render };
}
function renderMemorySopDrawer(el, state, memCbs, { onClose, isPublic = false } = {}) {
  const ui = memCbs.ensureMemUi();
  const sops = Array.isArray(state._activeRoleSops) ? state._activeRoleSops : [];
  const mem = (state._activeRoleMemory && typeof state._activeRoleMemory === "object" ? state._activeRoleMemory : null) || state.currentCard && state.currentCard.payload && state.currentCard.payload.role && state.currentCard.payload.role.institutional_memory || {};
  const mandatoryDocs = Array.isArray(mem.mandatory_docs) ? mem.mandatory_docs : [];
  const indexDocs = Array.isArray(mem.available_docs_index) ? mem.available_docs_index : [];
  const cautionCases = isPublic ? [] : Array.isArray(mem.caution_cases) ? mem.caution_cases : [];
  const staleCount = Number(mem.stale_doc_count || 0);
  const perms = !isPublic && mem.permissions && typeof mem.permissions === "object" ? mem.permissions : {};
  if (isPublic && ui.tab === "cases")
    ui.tab = "docs";
  const wrap = el("div", "oo-card-wrap oo-sop-drawer oo-mem-drawer");
  wrap.setAttribute("data-oo-sop-drawer", "1");
  const head = el("div", "oo-head");
  head.appendChild(el("span", "oo-badge oo-badge-role", isPublic ? "\uD83D\uDCD6 公开问答" : "\uD83D\uDCD6 岗位指引与企业规范"));
  head.appendChild(el("span", "oo-title", isPublic ? `公开指南（${indexDocs.length} 篇）` : `规程 ${sops.length} 项 · 规范 ${indexDocs.length} 篇${staleCount > 0 ? ` · 待复核 ${staleCount}` : ""}`));
  const closeBtn = el("button", "oo-btn", "收起");
  closeBtn.type = "button";
  closeBtn.setAttribute("data-oo-sop-drawer-close", "1");
  closeBtn.addEventListener("click", () => onClose && onClose());
  head.appendChild(closeBtn);
  wrap.appendChild(head);
  const tabs = el("div", "oo-mem-tabs");
  const tabSpecs = isPublic ? [{ id: "docs", label: `公开指南（${indexDocs.length}）` }] : [
    { id: "sop", label: `岗位规程（${sops.length + mandatoryDocs.length}）` },
    { id: "docs", label: `企业规范库（${indexDocs.length}）` },
    { id: "cases", label: `历史判例${cautionCases.length > 0 ? `（⚠ ${cautionCases.length}）` : ""}` }
  ];
  for (const t of tabSpecs) {
    const tb = el("button", "oo-btn oo-btn-sm" + (ui.tab === t.id ? " oo-btn-primary" : ""), t.label);
    tb.type = "button";
    tb.setAttribute("data-oo-mem-tab", t.id);
    tb.addEventListener("click", () => {
      ui.tab = t.id;
      if (t.id === "docs" && ui.docsList === null) {
        memCbs.loadDocs();
      } else if (t.id === "cases" && ui.casesList === null) {
        memCbs.loadCases();
      } else {
        memCbs.render();
      }
    });
    tabs.appendChild(tb);
  }
  wrap.appendChild(tabs);
  const body = el("div", "oo-body");
  if (ui.tab === "sop" && !isPublic) {
    if (sops.length === 0 && mandatoryDocs.length === 0 && cautionCases.length === 0) {
      body.appendChild(el("div", "oo-kv", "当前岗位暂无额外操作指引或必读规范。"));
    }
    for (const s of sops) {
      const box = el("div", "oo-item");
      const top = el("div", "oo-item-top");
      top.appendChild(el("strong", "", s.trigger || s.name || "操作指引"));
      box.appendChild(top);
      if (s.instructions)
        box.appendChild(el("div", "", s.instructions));
      body.appendChild(box);
    }
    if (mandatoryDocs.length > 0) {
      body.appendChild(el("div", "oo-sec-title", "必读企业规范（上岗自动下发）"));
      for (const d of mandatoryDocs) {
        const box = el("div", "oo-item oo-mem-item");
        box.setAttribute("data-oo-mem-mandatory-doc", d.slug || d.doc_id || "");
        const top = el("div", "oo-item-top");
        top.appendChild(el("strong", "", `${d.title || d.slug}（v${d.version || 1}）`));
        const badges = el("div", "oo-mem-badges");
        badges.appendChild(el("span", "oo-pill oo-pill-info", DOC_KIND_ZH[d.doc_kind] || d.doc_kind || "规范"));
        if (d.governance_tier === "L2_CONSTITUTIONAL") {
          badges.appendChild(el("span", "oo-pill oo-pill-warn", TIER_ZH.L2_CONSTITUTIONAL));
        }
        if (d.stale_warning) {
          badges.appendChild(el("span", "oo-pill oo-pill-warn", "待复核"));
        }
        top.appendChild(badges);
        box.appendChild(top);
        const desc = d.summary || d.content_excerpt || "";
        if (desc)
          box.appendChild(el("div", "oo-kv", desc));
        const actRow = el("div", "oo-actions");
        const readBtn = el("button", "oo-btn oo-btn-sm", "阅读全文");
        readBtn.type = "button";
        readBtn.setAttribute("data-oo-mem-read-doc", d.slug || d.doc_id || "");
        readBtn.addEventListener("click", () => memCbs.readDoc(d.slug || d.doc_id));
        actRow.appendChild(readBtn);
        box.appendChild(actRow);
        body.appendChild(box);
      }
    }
    if (cautionCases.length > 0) {
      body.appendChild(el("div", "oo-sec-title", "⚠ 历史踩坑警示"));
      for (const c of cautionCases) {
        const box = el("div", "oo-item oo-mem-caution");
        box.setAttribute("data-oo-mem-caution-case", c.case_id || "");
        const top = el("div", "oo-item-top");
        top.appendChild(el("strong", "", c.title || c.case_id));
        top.appendChild(el("span", "oo-pill oo-pill-err", "踩坑反例"));
        box.appendChild(top);
        if (c.lesson_learned)
          box.appendChild(el("div", "oo-kv", c.lesson_learned));
        body.appendChild(box);
      }
    }
  }
  if (ui.tab === "docs" || isPublic) {
    if (ui.docError) {
      body.appendChild(el("div", "oo-kv oo-mem-err", ui.docError));
    }
    const bar = el("div", "oo-mem-toolbar");
    const qInp = el("input", "oo-input oo-mem-search");
    qInp.type = "text";
    qInp.placeholder = "搜索规范标题、标识或关键词...";
    qInp.value = ui.docQuery || "";
    qInp.setAttribute("data-oo-mem-doc-search", "1");
    qInp.addEventListener("input", () => {
      ui.docQuery = qInp.value;
    });
    bar.appendChild(qInp);
    const searchBtn = el("button", "oo-btn oo-btn-sm", ui.docsLoading ? "检索中..." : "检索");
    searchBtn.type = "button";
    searchBtn.disabled = Boolean(ui.docsLoading);
    searchBtn.setAttribute("data-oo-mem-doc-search-btn", "1");
    searchBtn.addEventListener("click", () => memCbs.loadDocs());
    bar.appendChild(searchBtn);
    if (perms.can_create_doc_draft) {
      const addBtn = el("button", "oo-btn oo-btn-sm oo-btn-primary", ui.showDraftForm ? "取消起草" : "+ 起草规范");
      addBtn.type = "button";
      addBtn.setAttribute("data-oo-mem-new-doc-btn", "1");
      addBtn.addEventListener("click", () => {
        ui.showDraftForm = !ui.showDraftForm;
        memCbs.render();
      });
      bar.appendChild(addBtn);
    }
    body.appendChild(bar);
    if (ui.showDraftForm && perms.can_create_doc_draft) {
      const form = el("div", "oo-item oo-mem-form");
      form.setAttribute("data-oo-mem-draft-form", "1");
      const slugIn = el("input", "oo-input");
      slugIn.type = "text";
      slugIn.placeholder = "逻辑标识 slug（如 refund-sop）";
      slugIn.value = ui.draftSlug;
      slugIn.addEventListener("input", () => {
        ui.draftSlug = slugIn.value;
      });
      const titleIn = el("input", "oo-input");
      titleIn.type = "text";
      titleIn.placeholder = "规范文档标题";
      titleIn.value = ui.draftTitle;
      titleIn.addEventListener("input", () => {
        ui.draftTitle = titleIn.value;
      });
      const sumIn = el("input", "oo-input");
      sumIn.type = "text";
      sumIn.placeholder = "精炼摘要（上岗首屏投喂）";
      sumIn.value = ui.draftSummary;
      sumIn.addEventListener("input", () => {
        ui.draftSummary = sumIn.value;
      });
      const mdIn = el("textarea", "oo-input oo-mem-textarea");
      mdIn.rows = 4;
      mdIn.placeholder = "Markdown 正文内容...";
      mdIn.value = ui.draftContent;
      mdIn.addEventListener("input", () => {
        ui.draftContent = mdIn.value;
      });
      const saveBtn = el("button", "oo-btn oo-btn-sm oo-btn-primary", ui.submitting ? "保存中..." : "保存草稿");
      saveBtn.type = "button";
      saveBtn.disabled = Boolean(ui.submitting);
      saveBtn.setAttribute("data-oo-mem-save-draft", "1");
      saveBtn.addEventListener("click", () => memCbs.createDraftDoc());
      form.append(slugIn, titleIn, sumIn, mdIn, saveBtn);
      body.appendChild(form);
    }
    if (ui.activeDoc) {
      const reader = el("div", "oo-item oo-mem-reader");
      reader.setAttribute("data-oo-mem-doc-reader", ui.activeDoc.doc_id || "");
      const rTop = el("div", "oo-item-top");
      rTop.appendChild(el("strong", "", `${ui.activeDoc.title || ""}（v${ui.activeDoc.version || 1}）`));
      const closeR = el("button", "oo-btn oo-btn-sm", "返回列表");
      closeR.type = "button";
      closeR.addEventListener("click", () => {
        ui.activeDoc = null;
        memCbs.render();
      });
      rTop.appendChild(closeR);
      reader.appendChild(rTop);
      if (ui.activeDoc.summary) {
        reader.appendChild(el("div", "oo-kv", `摘要：${ui.activeDoc.summary}`));
      }
      const pre = el("pre", "oo-mem-md", String(ui.activeDoc.content_md || "（暂无正文）"));
      reader.appendChild(pre);
      if (ui.activeDoc.status === "DRAFT" && perms.can_publish_doc) {
        const pubBtn = el("button", "oo-btn oo-btn-sm oo-btn-primary", "发布生效");
        pubBtn.type = "button";
        pubBtn.setAttribute("data-oo-mem-publish-doc", ui.activeDoc.doc_id || "");
        pubBtn.addEventListener("click", () => memCbs.publishDoc(ui.activeDoc.doc_id));
        reader.appendChild(pubBtn);
      }
      body.appendChild(reader);
    } else {
      const docs = ui.docsList !== null ? ui.docsList : indexDocs;
      if (docs.length === 0) {
        body.appendChild(el("div", "oo-kv", "暂无可查阅的企业规范文档。"));
      }
      for (const d of docs) {
        const row = el("div", "oo-item oo-mem-item");
        row.setAttribute("data-oo-mem-doc-row", d.slug || d.doc_id || "");
        const top = el("div", "oo-item-top");
        top.appendChild(el("strong", "", `${d.title || d.slug}（v${d.version || 1}）`));
        const badges = el("div", "oo-mem-badges");
        badges.appendChild(el("span", "oo-pill oo-pill-info", DOC_KIND_ZH[d.doc_kind] || d.doc_kind || "规范"));
        if (d.status && DOC_STATUS_ZH[d.status]) {
          badges.appendChild(el("span", DOC_STATUS_ZH[d.status].cls, DOC_STATUS_ZH[d.status].text));
        }
        if (d.stale_warning)
          badges.appendChild(el("span", "oo-pill oo-pill-warn", "待复核"));
        top.appendChild(badges);
        row.appendChild(top);
        if (d.summary)
          row.appendChild(el("div", "oo-kv", d.summary));
        const acts = el("div", "oo-actions");
        const openBtn = el("button", "oo-btn oo-btn-sm", "阅读全文");
        openBtn.type = "button";
        openBtn.setAttribute("data-oo-mem-read-doc", d.doc_id || d.slug || "");
        openBtn.addEventListener("click", () => memCbs.readDoc(d.doc_id || d.slug));
        acts.appendChild(openBtn);
        if (d.status === "DRAFT" && perms.can_publish_doc) {
          const pubBtn = el("button", "oo-btn oo-btn-sm oo-btn-primary", "发布生效");
          pubBtn.type = "button";
          pubBtn.setAttribute("data-oo-mem-publish-doc", d.doc_id || "");
          pubBtn.addEventListener("click", () => memCbs.publishDoc(d.doc_id));
          acts.appendChild(pubBtn);
        }
        row.appendChild(acts);
        body.appendChild(row);
      }
    }
  }
  if (ui.tab === "cases" && !isPublic) {
    if (ui.caseError)
      body.appendChild(el("div", "oo-kv oo-mem-err", ui.caseError));
    const bar = el("div", "oo-mem-toolbar");
    const cInp = el("input", "oo-input oo-mem-search");
    cInp.type = "text";
    cInp.placeholder = "搜索判例标题、情境或避坑教训...";
    cInp.value = ui.caseQuery || "";
    cInp.setAttribute("data-oo-mem-case-search", "1");
    cInp.addEventListener("input", () => {
      ui.caseQuery = cInp.value;
    });
    bar.appendChild(cInp);
    const cBtn = el("button", "oo-btn oo-btn-sm", ui.casesLoading ? "检索中..." : "检索判例");
    cBtn.type = "button";
    cBtn.disabled = Boolean(ui.casesLoading);
    cBtn.setAttribute("data-oo-mem-case-search-btn", "1");
    cBtn.addEventListener("click", () => memCbs.loadCases());
    bar.appendChild(cBtn);
    body.appendChild(bar);
    const cases = ui.casesList !== null ? ui.casesList : cautionCases;
    if (cases.length === 0) {
      body.appendChild(el("div", "oo-kv", "暂无已核准入库的历史判例。"));
    }
    for (const c of cases) {
      const box = el("div", "oo-item oo-mem-item");
      box.setAttribute("data-oo-mem-case-row", c.case_id || "");
      const top = el("div", "oo-item-top");
      top.appendChild(el("strong", "", c.title || c.case_id));
      const oc = OUTCOME_ZH[c.outcome_kind] || { text: c.outcome_kind || "判例", cls: "oo-pill" };
      top.appendChild(el("span", oc.cls, oc.text));
      box.appendChild(top);
      if (c.context_summary)
        box.appendChild(el("div", "oo-kv", `情境：${c.context_summary}`));
      if (c.decision_rationale)
        box.appendChild(el("div", "oo-kv", `依据：${c.decision_rationale}`));
      if (c.lesson_learned)
        box.appendChild(el("div", "", `教训与指引：${c.lesson_learned}`));
      body.appendChild(box);
    }
  }
  wrap.appendChild(body);
  return wrap;
}

// ../antigravity-openontology/ui/src/renderer.js
function createM0CardController({ root, doc, bridge }) {
  const documentRef = doc || root.ownerDocument || globalThis.document;
  const urlHasDebug = (() => {
    try {
      const loc = documentRef && documentRef.defaultView && documentRef.defaultView.location || globalThis.location;
      return Boolean(loc && typeof loc.search === "string" && /[?&]debug=1(?:&|$)/.test(loc.search));
    } catch {
      return false;
    }
  })();
  const state = {
    currentCard: null,
    history: [],
    sessions: [],
    activeSessionId: null,
    loadingText: "",
    banner: null,
    rawFallback: null,
    activeRelTabByKey: new Map,
    dismissedReplies: new Set,
    lastCommittedCard: null,
    focusSeq: 0,
    focusSeqBySession: {},
    isFormDirty: false,
    pendingRemoteCard: null,
    hideSessionBar: false,
    showDebugJson: urlHasDebug,
    switcherMode: "directory",
    identityRoster: null,
    _switcherOpen: false,
    _switcherUi: null,
    societyOverview: null,
    _societyOpen: false,
    _societyUi: null,
    _societyRegistry: null
  };
  let dirtyGuardHost = null;
  let bannerHost = null;
  function refreshBannerBar() {
    if (!bannerHost)
      return;
    clearNode(bannerHost);
    if (state.loadingText)
      bannerHost.appendChild(el("div", "oo-status-banner", state.loadingText));
    if (!state.banner)
      return;
    const bCls = state.banner.isError ? "oo-status-banner oo-status-err" : state.banner.okToast ? "oo-status-banner oo-status-ok" : "oo-status-banner";
    const bDiv = el("div", bCls);
    bDiv.appendChild(el("span", "", state.banner.text));
    if (state.banner.auditCard) {
      const auditBtn = el("button", "oo-btn", "查看变更明细");
      auditBtn.type = "button";
      const auditRef = state.banner.auditCard;
      auditBtn.addEventListener("click", () => pushCard(auditRef));
      bDiv.appendChild(auditBtn);
    }
    if (state.banner.sessionExpired && bridge && bridge.canSendMessage && bridge.canSendMessage()) {
      const reopenBar = el("div", "oo-actions");
      const reopenBtn = el("button", "oo-btn oo-btn-primary", "\uD83D\uDD04 请助手重新打开此岗位会话");
      reopenBtn.type = "button";
      reopenBtn.addEventListener("click", () => {
        const c = state.currentCard || {};
        notifyChat(`当前卡片会话已过期，请以「${formatActorRole(c.actor && c.actor.role) || "原岗位"}」身份在${c.mode === "sandbox" ? "沙盘模式" : "正式库"}下重新打开「${c.ontology || "当前业务系统"}」的工作台。`);
      });
      reopenBar.appendChild(reopenBtn);
      bDiv.appendChild(reopenBar);
    }
    bannerHost.appendChild(bDiv);
  }
  function setBanner(text, isError = false, extra = {}) {
    state.banner = text ? { text, isError, ...extra } : null;
    if (bannerHost && state.isFormDirty)
      refreshBannerBar();
    else
      render();
  }
  function refreshDirtyGuardBar() {
    if (!dirtyGuardHost)
      return;
    clearNode(dirtyGuardHost);
    if (!state.pendingRemoteCard)
      return;
    const bar = renderPendingRemoteBar(el, state, (c) => {
      if (typeof state.pendingRemoteFocusSeq === "number" && state.pendingRemoteFocusSeq > 0) {
        const psid = state.pendingRemoteSessionId || c && c.session_id || state.activeSessionId || "__default__";
        state.focusSeqBySession = state.focusSeqBySession || {};
        state.focusSeqBySession[psid] = Math.max(state.focusSeqBySession[psid] || 0, state.pendingRemoteFocusSeq);
        state.focusSeq = state.focusSeqBySession[psid];
      }
      state.pendingRemoteFocusSeq = 0;
      state.pendingRemoteSessionId = null;
      state.isFormDirty = false;
      state.pendingRemoteCard = null;
      pushCard(c);
    }, () => {
      state.pendingRemoteCard = null;
      refreshDirtyGuardBar();
    });
    if (bar)
      dirtyGuardHost.appendChild(bar);
  }
  const focusSync = createFocusSyncManager({
    state,
    bridge,
    extractToolPayload,
    onApplyRemoteCard: (c) => pushCard(c),
    onPendingChange: refreshDirtyGuardBar
  });
  function el(tag, className, text) {
    const node = documentRef.createElement(tag);
    if (className)
      node.className = className;
    if (text !== undefined && text !== null)
      node.textContent = String(text);
    return node;
  }
  function clearNode(node) {
    node.textContent = "";
    if (node.children && typeof node.children.length === "number") {
      while (node.firstChild)
        node.removeChild(node.firstChild);
    }
  }
  function isSessionExpiredError(err) {
    if (!err)
      return false;
    return err.code === "SESSION_NOT_FOUND" || /Unknown or (?:already )?closed M0 session_id/i.test(String(err.message || ""));
  }
  function _historyFrameKey(c) {
    if (!c)
      return "";
    if (c.card_type === "entity") {
      const view = c.payload?.view || "";
      const et = c.payload?.entity_type || c.payload?.entity || "";
      const pk = view === "detail" ? String(c.payload?.primary_key ?? "") : "";
      return `entity:${view}:${et}:${pk}`;
    }
    if (c.card_type === "service") {
      return `service:${c.payload?.phase || ""}:${c.payload?.target?.name || c.title || ""}`;
    }
    return `${c.card_type}:${c.title || ""}`;
  }
  function pushCard(card, { replaceTop = false, keepBanner = false } = {}) {
    if (!card || card.schema !== CARD_SCHEMA)
      return;
    const isCommittedService = card.card_type === "service" && card.payload?.phase === "committed";
    if (isCommittedService || card.card_type === "mailbox" && state.currentCard?.card_type === "mailbox") {
      state.writeGeneration = (state.writeGeneration || 0) + 1;
    }
    const prev = state.currentCard;
    if (state._counterChat)
      state._counterChat.open = false;
    if (state._staffQueue)
      state._staffQueue.open = false;
    if (prev && prev.session_id && card.session_id && prev.session_id !== card.session_id) {
      state._switcherOpen = false;
      state._allowAdminSwitch = false;
      state._adminIdentity = null;
      state._bindingsOpen = false;
      state._bindingsData = null;
      state._bindingsError = null;
      state._issuedAgentLease = null;
      state._bindAgentFormOpen = false;
      state._bindAgentError = "";
      state._bindAgentDraft = null;
      state._lastSubmittedFormDraft = null;
      state.linkedIdentities = [];
      state.history = [];
    } else if (card.card_type === "role" || card.card_type === "mailbox") {
      state._lastSubmittedFormDraft = null;
      state.history = [];
    } else if (!replaceTop && prev && prev.card_id !== card.card_id) {
      const sameEntityDetail = prev.card_type === "entity" && card.card_type === "entity" && prev.payload?.view === "detail" && card.payload?.view === "detail" && prev.payload?.entity_type === card.payload?.entity_type && String(prev.payload?.primary_key) === String(card.payload?.primary_key);
      const sameEntityTable = prev.card_type === "entity" && card.card_type === "entity" && prev.payload?.view === "table" && card.payload?.view === "table" && prev.payload?.entity_type === card.payload?.entity_type;
      const prevPhase = prev.card_type === "service" ? prev.payload?.phase || "" : "";
      const skipPrevEphemeral = prevPhase === "rejected" || isCommittedService && (prevPhase === "dry_run_preview" || prevPhase === "form") || card.card_type === "service" && card.payload?.phase === "dry_run_preview" && prevPhase === "dry_run_preview";
      if (!sameEntityDetail && !sameEntityTable && !skipPrevEphemeral) {
        const prevKey = _historyFrameKey(prev);
        const dupIdx = prevKey ? state.history.findIndex((h) => _historyFrameKey(h) === prevKey) : -1;
        if (dupIdx >= 0) {
          state.history = state.history.slice(0, dupIdx);
        }
        state.history.push({ ...prev, _ooWriteGen: prev._ooWriteGen ?? (state.writeGeneration || 0) });
      }
    }
    if (isCommittedService) {
      state.history = state.history.filter((h) => !(h.card_type === "service" && (h.payload?.phase === "dry_run_preview" || h.payload?.phase === "rejected" || h.payload?.phase === "form")));
    }
    const curKey = _historyFrameKey(card);
    if (curKey && state.history.length > 0) {
      const existingIdx = state.history.findIndex((h) => _historyFrameKey(h) === curKey);
      if (existingIdx >= 0) {
        state.history = state.history.slice(0, existingIdx);
      }
    }
    if (state.history.length > 8) {
      state.history = [state.history[0], ...state.history.slice(-7)];
    }
    state.currentCard = { ...card, _ooWriteGen: state.writeGeneration || 0 };
    state.isFormDirty = false;
    state.pendingRemoteCard = null;
    if (card.session_id)
      state.activeSessionId = card.session_id;
    if (!keepBanner)
      state.banner = null;
    state.loadingText = "";
    focusSync.syncRightToLeft(state.currentCard);
    render();
  }
  async function invokeServerTool(name, args, label, opts = {}) {
    if (!bridge || typeof bridge.callServerTool !== "function") {
      setBanner("当前环境不支持直接执行卡片操作", true);
      return null;
    }
    state._inFlightRpc = (state._inFlightRpc || 0) + 1;
    state.loadingText = label || "正在处理，请稍候...";
    if (!opts.keepBanner)
      state.banner = null;
    if (bannerHost && state.isFormDirty)
      refreshBannerBar();
    else
      render();
    try {
      const res = await bridge.callServerTool({ name, arguments: args || {} });
      const parsed = extractToolPayload(res);
      state.loadingText = "";
      if (parsed.sessions)
        state.sessions = parsed.sessions;
      ingestRoleDashboardMeta(state, parsed);
      const seq = parsed.data && parsed.data.focus_seq || res && res.structuredContent && res.structuredContent.focus_seq;
      if (typeof seq === "number" && seq > 0) {
        const resSid = parsed.card && parsed.card.session_id || args && args.session_id || state.activeSessionId || "__default__";
        state.focusSeqBySession = state.focusSeqBySession || {};
        state.focusSeqBySession[resSid] = Math.max(state.focusSeqBySession[resSid] || 0, seq);
        state.focusSeq = state.focusSeqBySession[resSid];
      }
      if (opts.silent)
        return parsed;
      if (parsed.card) {
        pushCard(parsed.card, {
          replaceTop: Boolean(opts.replaceTop),
          keepBanner: Boolean(opts.successToast)
        });
        if (opts.successToast) {
          setBanner(opts.successToast, false, { okToast: true, auditCard: opts.auditCard || null });
        }
        return parsed;
      }
      if (parsed.error) {
        if (name === "call_readonly_service" && clearStaleReadonlyResult(state, parsed.error, args && args.params)) {
          render();
        }
        if (isSessionExpiredError(parsed.error)) {
          setBanner("当前业务会话已过期或已关闭（可能是服务重启所致），请重新打开该岗位工作台。", true, {
            sessionExpired: true
          });
        } else {
          setBanner(`操作未通过：${parsed.error.message}`, true);
        }
        return parsed;
      }
      setBanner(opts.successToast || "操作已执行完成", false, { okToast: Boolean(opts.successToast) });
      return parsed;
    } catch (err) {
      state.loadingText = "";
      setBanner(`操作失败：${err && err.message ? err.message : String(err)}`, true);
      return null;
    } finally {
      state._inFlightRpc = Math.max(0, (state._inFlightRpc || 1) - 1);
    }
  }
  async function executeWriteAction({ sessionId, action, params, niceLabel, directCommit = true }) {
    const sid = sessionId || state.activeSessionId;
    state._lastSubmittedFormDraft = {
      sessionId: sid,
      action: String(action || ""),
      params: params && typeof params === "object" ? { ...params } : {}
    };
    if (!directCommit) {
      return invokeServerTool("dry_run_action", { session_id: sid, action, params, form_only: false }, `正在预演「${niceLabel}」...`);
    }
    const dryParsed = await invokeServerTool("dry_run_action", { session_id: sid, action, params, form_only: false }, `正在提交「${niceLabel}」...`, { silent: true });
    if (!dryParsed)
      return null;
    if (dryParsed.error) {
      if (dryParsed.card) {
        pushCard(dryParsed.card);
      } else {
        setBanner(`操作未通过：${dryParsed.error.message}`, true);
      }
      return dryParsed;
    }
    const dryCard = dryParsed.card;
    const commitIntent = dryCard && dryCard.payload && dryCard.payload.phase === "dry_run_preview" && Array.isArray(dryCard.interactions) ? dryCard.interactions.find((i) => i && String(i.id || "").startsWith("commit_") && i.execution) : null;
    if (!commitIntent) {
      if (dryCard)
        pushCard(dryCard);
      else
        render();
      return dryParsed;
    }
    const commitParsed = await invokeServerTool(commitIntent.execution.tool, commitIntent.execution.params, `正在提交「${niceLabel}」...`, { silent: true });
    if (!commitParsed)
      return null;
    if (commitParsed.error) {
      if (commitParsed.card)
        pushCard(commitParsed.card);
      else
        setBanner(`操作未通过：${commitParsed.error.message}`, true);
      return commitParsed;
    }
    state.writeGeneration = (state.writeGeneration || 0) + 1;
    state._lastSubmittedFormDraft = null;
    const committedCard = commitParsed.card;
    if (committedCard && committedCard.payload && committedCard.payload.phase === "committed") {
      state.lastCommittedCard = committedCard;
      const viewIntent = Array.isArray(committedCard.interactions) ? committedCard.interactions.find((i) => i && String(i.id || "").startsWith("view_after_") && i.execution && i.execution.tool === "query_objects") : null;
      const obList = Array.isArray(committedCard.payload?.staged_outbox) ? committedCard.payload.staged_outbox : [];
      const hasSyncReject = obList.some((ob) => ob && ob.outbox_result && (ob.outbox_result.rejected || String(ob.outbox_result.outcome || "").startsWith("rejected")));
      if (viewIntent && !hasSyncReject) {
        const curIsForm = Boolean(state.currentCard && state.currentCard.card_type === "service" && state.currentCard.payload?.phase === "form");
        return invokeServerTool("query_objects", viewIntent.execution.params, `正在刷新最新单据...`, {
          replaceTop: curIsForm,
          successToast: `✓ 「${niceLabel}」已提交生效`,
          auditCard: committedCard
        });
      }
      pushCard(committedCard);
      return commitParsed;
    }
    if (committedCard)
      pushCard(committedCard);
    else
      setBanner(`✓ 「${niceLabel}」已提交生效`, false, { okToast: true });
    return commitParsed;
  }
  async function refreshSessions() {
    const parsed = await invokeServerTool("list_active_sessions", {}, "正在刷新活跃业务会话...");
    if (parsed && parsed.sessions) {
      state.sessions = parsed.sessions;
      const sid = state.currentCard && state.currentCard.session_id || state.activeSessionId || state.sessions[0] && state.sessions[0].session_id;
      if (sid && (!state.currentCard || state.currentCard.card_type === "role")) {
        await invokeServerTool("get_role_handbook", { session_id: sid }, "正在刷新岗位工作台与待办...");
      } else {
        render();
      }
    }
  }
  async function notifyChat(text) {
    if (!bridge || typeof bridge.sendMessage !== "function")
      return false;
    try {
      await bridge.sendMessage(text);
      setBanner("已同步到对话 ✓", false);
      return true;
    } catch (err) {
      setBanner(`同步到对话失败：${err && err.message ? err.message : String(err)}`, true);
      return false;
    }
  }
  function buildSchemaForm(opts) {
    return buildSchemaFormWithCtx({
      documentRef,
      root,
      state,
      el,
      invokeServerTool,
      executeWriteAction,
      renderAttachmentInput: (attOpts) => createAttachmentInputWithCtx({ documentRef, root, state, el, bridge, setBanner }, attOpts)
    }, opts);
  }
  function renderWorkItemAction(intent, hostBox, resultSchema = null) {
    const cls = intent.style === "primary" ? "oo-btn oo-btn-primary" : intent.style === "danger" ? "oo-btn oo-btn-danger" : "oo-btn";
    const btn = el("button", cls, intent.label || "执行");
    btn.type = "button";
    if (intent.id)
      btn.setAttribute("data-oo-interaction-id", String(intent.id));
    btn.addEventListener("click", async () => {
      if (!intent.execution) {
        if (String(intent.id || "").startsWith("cancel_")) {
          if (state.history.length > 0) {
            state.currentCard = state.history.pop();
            render();
          } else {
            btn.textContent = "已取消预览";
            btn.disabled = true;
          }
          return;
        }
        if (intent.fallback_prompt)
          await notifyChat(intent.fallback_prompt);
        return;
      }
      const execTool = intent.execution.tool;
      const execParams = { ...intent.execution.params || {} };
      if (execTool === "query_objects" && !execParams.session_id && state.activeSessionId) {
        execParams.session_id = state.activeSessionId;
      }
      const isCompleteOp = execTool === "work_items" && (execParams.op === "complete" || execParams.op === "sandbox_simulate_complete");
      const isRejectOp = execTool === "work_items" && (execParams.op === "reject" || execParams.op === "sandbox_simulate_reject");
      if (isCompleteOp || isRejectOp) {
        let promptBox = hostBox.querySelector(".oo-inline-confirm");
        if (promptBox) {
          promptBox.remove();
          return;
        }
        promptBox = el("form", "oo-form oo-inline-confirm");
        const rProps = isCompleteOp && resultSchema && resultSchema.properties && typeof resultSchema.properties === "object" ? Object.entries(resultSchema.properties) : [];
        const rReq = new Set(Array.isArray(resultSchema?.required) ? resultSchema.required : []);
        promptBox.appendChild(el("div", "oo-form-head", isRejectOp ? "填写退单原因" : rProps.length > 0 ? "填写处理回执表单" : "填写完成说明（可选）"));
        const structCtrls = new Map;
        if (rProps.length > 0) {
          const rGrid = el("div", "oo-form-grid");
          for (const [rk, rs] of rProps) {
            const box = el("div", "oo-field");
            const lbl = String(rs?.description || rs?.title || formatFieldLabel(rk));
            box.appendChild(el("label", "oo-label", lbl + (rReq.has(rk) ? " *" : "")));
            const isAttachmentField = Boolean(rs && (rs["x-oo-attachment"] || rs.format === "oo-attachment" || Array.isArray(rs.anyOf) && rs.anyOf.some((s) => s && (s["x-oo-attachment"] || s.format === "oo-attachment"))));
            if (isAttachmentField) {
              box.className = "oo-field oo-field-wide";
              const attCtrl = createAttachmentInputWithCtx({ documentRef, root, state, el, bridge, setBanner }, {
                fname: rk,
                fieldTitle: lbl,
                initialValue: isAttachmentRefObj(rs?.default) ? rs.default : null,
                disabled: false,
                sessionId: execParams.session_id || state.activeSessionId
              });
              attCtrl.node.setAttribute("data-oo-result-field", rk);
              box.appendChild(attCtrl.node);
              rGrid.appendChild(box);
              structCtrls.set(rk, {
                ctrl: attCtrl.node,
                getAttachment: attCtrl.getValue,
                rtype: "attachment",
                required: rReq.has(rk),
                label: lbl
              });
              continue;
            }
            const rtype = resolvePropType(rs);
            let c;
            if (rtype === "boolean") {
              const grp = el("div", "oo-bool-group");
              grp.setAttribute("data-oo-result-field", rk);
              let picked = typeof rs?.default === "boolean" ? rs.default : null;
              const isApprovalField = /(?:^approved$|^is_approved$|^agree$|^accepted$|审批通过|同意)/i.test(`${rk} ${lbl}`);
              const yesBtn = el("button", "oo-bool-opt", isApprovalField ? "✓ 是 / 同意" : "✓ 是");
              yesBtn.type = "button";
              yesBtn.setAttribute("data-oo-bool-choice", "true");
              const noBtn = el("button", "oo-bool-opt", isApprovalField ? "✕ 否 / 驳回" : "✕ 否");
              noBtn.type = "button";
              noBtn.setAttribute("data-oo-bool-choice", "false");
              const syncBoolStyle = () => {
                yesBtn.className = picked === true ? "oo-bool-opt oo-bool-opt-yes" : "oo-bool-opt";
                noBtn.className = picked === false ? "oo-bool-opt oo-bool-opt-no" : "oo-bool-opt";
                grp.setAttribute("data-oo-bool-val", picked === null ? "" : String(picked));
              };
              yesBtn.addEventListener("click", () => {
                picked = true;
                syncBoolStyle();
              });
              noBtn.addEventListener("click", () => {
                picked = false;
                syncBoolStyle();
              });
              syncBoolStyle();
              grp.append(yesBtn, noBtn);
              box.appendChild(grp);
              rGrid.appendChild(box);
              structCtrls.set(rk, {
                ctrl: grp,
                getBool: () => picked,
                rtype,
                required: rReq.has(rk),
                label: lbl
              });
              continue;
            } else if (rtype === "enum") {
              c = el("select", "oo-input");
              const chLbls = rs && rs["x-oo-choice-labels"] || null;
              for (const ov of rs.enum || []) {
                const o = el("option", "", formatStatus(ov, chLbls));
                o.value = String(ov);
                if (rs?.default !== undefined && String(rs.default) === String(ov))
                  o.selected = true;
                c.appendChild(o);
              }
            } else if (rtype === "decimal") {
              c = el("input", "oo-input");
              c.type = "text";
              c.setAttribute("inputmode", "decimal");
              if (rs?.default !== undefined && rs?.default !== null)
                c.value = String(rs.default);
            } else if (rtype === "integer" || rtype === "number") {
              c = el("input", "oo-input");
              c.type = "number";
              c.step = rtype === "integer" ? "1" : "any";
              if (rs?.default !== undefined && rs?.default !== null)
                c.value = String(rs.default);
            } else if (LONG_TEXT_FIELD_RE.test(rk)) {
              box.className = "oo-field oo-field-wide";
              c = el("textarea", "oo-input oo-textarea");
              c.rows = 2;
              c.placeholder = `请输入${lbl}`;
              if (rs?.default !== undefined && rs?.default !== null)
                c.value = String(rs.default);
            } else {
              c = el("input", "oo-input");
              c.type = "text";
              c.placeholder = `请输入${lbl}`;
              if (rs?.default !== undefined && rs?.default !== null)
                c.value = String(rs.default);
            }
            c.setAttribute("data-oo-result-field", rk);
            box.appendChild(c);
            rGrid.appendChild(box);
            structCtrls.set(rk, { ctrl: c, rtype, required: rReq.has(rk), label: lbl });
          }
          promptBox.appendChild(rGrid);
        }
        const noteField = el("div", "oo-field oo-field-wide");
        noteField.style.marginTop = "6px";
        noteField.appendChild(el("label", "oo-label", isRejectOp ? "退单原因 *" : rProps.length > 0 ? "补充备注（可选）" : "处理说明"));
        const inp = el("input", "oo-input");
        inp.type = "text";
        inp.style.width = "100%";
        inp.placeholder = isRejectOp ? "请输入退单原因（必填）" : rProps.length > 0 ? "如有其他补充情况可在此填写（可选）" : "请输入处理结论或完成说明";
        inp.setAttribute("data-oo-reason", "true");
        noteField.appendChild(inp);
        promptBox.appendChild(noteField);
        const errLine = el("div", "oo-form-err", "");
        errLine.style.display = "none";
        promptBox.appendChild(errLine);
        const bar = el("div", "oo-actions");
        const okBtn = el("button", isRejectOp ? "oo-btn oo-btn-danger" : "oo-btn oo-btn-primary", isRejectOp ? "确认退回" : "确认完成");
        okBtn.type = "submit";
        const cancelBtn = el("button", "oo-btn", "取消");
        cancelBtn.type = "button";
        cancelBtn.addEventListener("click", () => promptBox.remove());
        bar.append(okBtn, cancelBtn);
        promptBox.appendChild(bar);
        promptBox.addEventListener("submit", async (ev) => {
          ev.preventDefault();
          errLine.style.display = "none";
          const note = String(inp.value || "").trim();
          if (isRejectOp && !note) {
            errLine.textContent = "请填写退单原因";
            errLine.style.display = "";
            return;
          }
          const finalParams = { ...execParams };
          if (structCtrls.size > 0) {
            const rp = {};
            for (const [rk, rm] of structCtrls.entries()) {
              if (rm.rtype === "attachment") {
                const attVal = typeof rm.getAttachment === "function" ? rm.getAttachment() : null;
                if (!attVal && rm.required) {
                  errLine.textContent = `请上传必填附件：${rm.label}`;
                  errLine.style.display = "";
                  return;
                }
                if (attVal)
                  rp[rk] = attVal;
              } else if (rm.rtype === "boolean") {
                const bVal = typeof rm.getBool === "function" ? rm.getBool() : Boolean(rm.ctrl.checked);
                if (bVal === null && rm.required) {
                  errLine.textContent = `请选择必填项：${rm.label}`;
                  errLine.style.display = "";
                  return;
                }
                if (bVal !== null)
                  rp[rk] = bVal;
              } else {
                const rv = String(rm.ctrl.value ?? "").trim();
                if (!rv && rm.required) {
                  errLine.textContent = `请填写必填项：${rm.label}`;
                  errLine.style.display = "";
                  return;
                }
                if (rv !== "") {
                  if (rm.rtype === "integer") {
                    const n = parseInt(rv, 10);
                    if (Number.isNaN(n)) {
                      errLine.textContent = `「${rm.label}」必须填写整数`;
                      errLine.style.display = "";
                      return;
                    }
                    rp[rk] = n;
                  } else if (rm.rtype === "number") {
                    const n = parseFloat(rv);
                    if (Number.isNaN(n)) {
                      errLine.textContent = `「${rm.label}」必须填写数字`;
                      errLine.style.display = "";
                      return;
                    }
                    rp[rk] = n;
                  } else if (rm.rtype === "decimal") {
                    if (!DECIMAL_STR_RE.test(rv)) {
                      errLine.textContent = `「${rm.label}」必须填写合法数字`;
                      errLine.style.display = "";
                      return;
                    }
                    rp[rk] = rv;
                  } else if (rm.rtype === "array" || rm.rtype === "object") {
                    try {
                      rp[rk] = JSON.parse(rv);
                    } catch {
                      errLine.textContent = `「${rm.label}」JSON 格式不正确`;
                      errLine.style.display = "";
                      return;
                    }
                  } else {
                    rp[rk] = rv;
                  }
                }
              }
            }
            finalParams.result_payload = rp;
            if (!note) {
              const firstStr = Object.values(rp).find((v) => typeof v === "string" && v.trim());
              if (firstStr)
                finalParams.resolution = String(firstStr);
            }
          }
          if (isRejectOp)
            finalParams.reason = note;
          else if (note)
            finalParams.resolution = note;
          const toastMsg = isRejectOp ? "✓ 已退回该任务" : "✓ 已提交处理回执，已归档至「我的已办」";
          await invokeServerTool(execTool, finalParams, `正在执行「${intent.label}」...`, {
            successToast: toastMsg
          });
        });
        hostBox.appendChild(promptBox);
        if (typeof promptBox.scrollIntoView === "function") {
          promptBox.scrollIntoView({ behavior: "smooth", block: "end" });
        }
        if (typeof inp.focus === "function")
          inp.focus();
        return;
      }
      let wiToast = "";
      if (execTool === "work_items") {
        if (execParams.op === "start")
          wiToast = "✓ 已认领并开始处理";
        else if (execParams.op === "release")
          wiToast = "✓ 已释放回公共待抢池";
        else if (execParams.op === "cancel")
          wiToast = "✓ 已取消该任务";
      }
      await invokeServerTool(execTool, execParams, `正在执行「${intent.label || "操作"}」...`, wiToast ? { successToast: wiToast } : {});
    });
    return btn;
  }
  function renderRolePayload(body, card) {
    const p = card.payload || {};
    const role = p.role || {};
    const inbox = p.inbox || {};
    const shortcuts = p.shortcuts || {};
    const sid = card.session_id || state.activeSessionId;
    const roleLabels = p.role_labels && typeof p.role_labels === "object" ? p.role_labels : {};
    const fieldLabels = p.field_labels && typeof p.field_labels === "object" ? p.field_labels : {};
    const isPublicPortal = Boolean(card.actor && card.actor.role === "__public__" || role.public);
    const sops = Array.isArray(role.sops) ? role.sops : [];
    if (!isPublicPortal && sops.length > 0) {
      const sopWrap = el("div", "oo-sop-banner");
      const sopHead = el("div", "oo-sop-head");
      const firstSop = sops[0] || {};
      const firstTitle = firstSop.trigger || firstSop.name || "操作指引";
      const firstSnippet = String(firstSop.instructions || "").replace(/\s+/g, " ").trim();
      const shortSnippet = firstSnippet.length > 48 ? `${firstSnippet.slice(0, 48)}…` : firstSnippet;
      const previewEl = el("div", "oo-sop-preview");
      previewEl.appendChild(el("strong", "", `\uD83D\uDCD6 岗位操作指引（${sops.length}）：${firstTitle}`));
      if (shortSnippet)
        previewEl.appendChild(el("span", "", ` — ${shortSnippet}`));
      const sopToggle = el("button", "oo-btn oo-btn-subtle", "展开全文 ▸");
      sopToggle.type = "button";
      sopHead.append(previewEl, sopToggle);
      const sopBody = el("div", "oo-collapse-body");
      sopBody.style.display = "none";
      for (const s of sops) {
        const box = el("div", "oo-item");
        const top = el("div", "oo-item-top");
        top.appendChild(el("strong", "", s.trigger || s.name || "操作指引"));
        box.appendChild(top);
        if (s.instructions)
          box.appendChild(el("div", "", s.instructions));
        sopBody.appendChild(box);
      }
      let sopOpen = false;
      sopToggle.addEventListener("click", () => {
        sopOpen = !sopOpen;
        sopBody.style.display = sopOpen ? "" : "none";
        sopToggle.textContent = sopOpen ? "收起指引 ▾" : "展开全文 ▸";
      });
      sopWrap.append(sopHead, sopBody);
      body.appendChild(sopWrap);
    }
    if (isPublicPortal) {
      const portalChatSec = renderPublicRoleCounterSection(el, role, sid, counterChatCbs);
      if (portalChatSec)
        body.appendChild(portalChatSec);
    }
    const wOps = Array.isArray(shortcuts.write_ops) ? shortcuts.write_ops : [];
    const rOps = Array.isArray(shortcuts.readonly_ops) ? shortcuts.readonly_ops : [];
    if (wOps.length > 0 || rOps.length > 0) {
      body.appendChild(el("div", "oo-sec-title", isPublicPortal ? "自助办理入口" : "快捷办理"));
      const bar = el("div", "oo-actions");
      const formHost = el("div", "oo-inline-form-host");
      const rlsLocks = card.actor && card.actor.rls_tags && typeof card.actor.rls_tags === "object" ? card.actor.rls_tags : {};
      const openShortcutForm = (targetName, displayLabel, readonly, schema, desc, requiresConfirm = false) => {
        const propEntries = schema && schema.properties ? Object.entries(schema.properties) : [];
        if (propEntries.length === 0) {
          if (readonly) {
            const { service, operation } = splitServiceTarget(targetName);
            invokeServerTool("call_readonly_service", { session_id: sid, service, operation, params: {}, form_only: false }, `正在查询「${displayLabel}」...`);
          } else {
            executeWriteAction({
              sessionId: sid,
              action: targetName,
              params: {},
              niceLabel: displayLabel,
              directCommit: !requiresConfirm
            });
          }
          return;
        }
        if (bridge && typeof bridge.callServerTool === "function") {
          if (readonly) {
            const { service, operation } = splitServiceTarget(targetName);
            invokeServerTool("call_readonly_service", { session_id: sid, service, operation, params: {}, form_only: true }, `正在打开「${displayLabel}」查询表单...`);
          } else {
            invokeServerTool("dry_run_action", { session_id: sid, action: targetName, params: {}, form_only: true }, `正在打开「${displayLabel}」表单...`);
          }
          return;
        }
        clearNode(formHost);
        formHost.appendChild(buildSchemaForm({
          sessionId: sid,
          targetName,
          displayLabel,
          readonly,
          inputSchema: schema,
          initialParams: {},
          lockedFields: rlsLocks,
          description: desc,
          requiresConfirm,
          mode: card.mode || "live",
          onClose: () => clearNode(formHost)
        }));
      };
      for (const op of wOps) {
        const label = formatActionLabel(op.name, op.description);
        const reqConf = Boolean(op.requires_confirm);
        const isDanger = op.style !== undefined ? op.style === "danger" : reqConf;
        const btn = el("button", isDanger ? "oo-btn oo-btn-danger" : "oo-btn oo-btn-primary", isDanger ? `⚠ ${label}` : `⚡ ${label}`);
        btn.type = "button";
        btn.title = op.description || formatActionLabel(op.name);
        btn.addEventListener("click", () => openShortcutForm(op.name, label, false, op.input_schema, op.description, reqConf));
        bar.appendChild(btn);
      }
      for (const op of rOps) {
        const targetName = `${op.service}.${op.operation}`;
        const label = op.display_label || formatActionLabel(targetName, op.description);
        const btn = el("button", "oo-btn", `\uD83D\uDD0D ${label}`);
        btn.type = "button";
        btn.title = op.description || formatActionLabel(targetName);
        btn.addEventListener("click", () => openShortcutForm(targetName, label, true, op.input_schema, op.description, false));
        bar.appendChild(btn);
      }
      body.appendChild(bar);
      body.appendChild(formHost);
    }
    const pendingSummary = Array.isArray(p.pending_summary) ? p.pending_summary : [];
    const entities = Array.isArray(shortcuts.entities) ? shortcuts.entities : [];
    const entityLabels = shortcuts.entity_labels && typeof shortcuts.entity_labels === "object" ? shortcuts.entity_labels : {};
    const entityCounts = shortcuts.entity_counts && typeof shortcuts.entity_counts === "object" ? shortcuts.entity_counts : {};
    if (pendingSummary.length > 0 || entities.length > 0) {
      body.appendChild(el("div", "oo-sec-title", "业务台账与待处理队列"));
      if (pendingSummary.length > 0) {
        const pBar = el("div", "oo-pending-bar");
        for (const ps of pendingSummary) {
          const eDisp = formatEntityLabel(ps.entity, { [ps.entity]: ps.entity_label });
          const stDisp = ps.status_label || formatStatus(ps.status);
          const stLow = String(ps.status || "").toLowerCase();
          const looksPending = typeof ps.is_pending === "boolean" ? ps.is_pending : /^(open|pending|draft|in_progress|submitted|waiting|review|pending_approval|pending_review|dispatched|assigned|new|unpaid|requested|created|queued|preparing)$/.test(stLow) || /^(待|未|草稿|审核|审批|处理中|已派|已提|已受|异常|挂起)/.test(stDisp);
          const pBtn = el("button", looksPending ? "oo-pending-pill" : "oo-pending-pill oo-pending-pill-neutral", `${looksPending ? "\uD83D\uDD14" : "\uD83D\uDCCB"} ${stDisp}${eDisp}：${ps.count} 条`);
          pBtn.type = "button";
          pBtn.addEventListener("click", () => invokeServerTool("query_objects", {
            session_id: sid,
            entity: ps.entity,
            where: { [ps.status_field || "status"]: ps.status },
            limit: 20,
            view_mode: "table"
          }, `正在查看${stDisp}${eDisp}...`));
          pBar.appendChild(pBtn);
        }
        body.appendChild(pBar);
      }
      if (entities.length > 0) {
        const entityKinds = shortcuts.entity_kinds && typeof shortcuts.entity_kinds === "object" ? shortcuts.entity_kinds : {};
        const entityModules = shortcuts.entity_modules && typeof shortcuts.entity_modules === "object" ? shortcuts.entity_modules : {};
        const moduleLabels = shortcuts.module_labels && typeof shortcuts.module_labels === "object" ? shortcuts.module_labels : {};
        const navPlan = groupEntitiesForRoleNav(entities, entityKinds, entityModules, moduleLabels, entityCounts);
        const makeEntBtn = (ename) => {
          const dispName = formatEntityLabel(ename, entityLabels);
          const cnt = entityCounts[ename];
          const countSuffix = typeof cnt === "number" ? `（${cnt}）` : "";
          const icon = entityKindIcon(entityKinds[ename]);
          const eBtn = el("button", "oo-btn", `${icon} ${dispName}${countSuffix}`);
          eBtn.type = "button";
          eBtn.title = dispName;
          eBtn.addEventListener("click", () => invokeServerTool("query_objects", { session_id: sid, entity: ename, limit: 20, view_mode: "table" }, `正在查询 ${dispName}...`));
          return eBtn;
        };
        if (navPlan.grouped && navPlan.groups.length > 0) {
          for (const grp of navPlan.groups) {
            const gWrap = el("div", "oo-collapse-wrap");
            gWrap.setAttribute("data-oo-entity-group", grp.key);
            let isOpen = !grp.defaultCollapsed;
            const gToggle = el("button", "oo-btn oo-btn-subtle", `${grp.label}（${grp.items.length}） ${isOpen ? "▾" : "▸"}`);
            gToggle.type = "button";
            const gBody = el("div", "oo-actions oo-collapse-body");
            gBody.style.display = isOpen ? "" : "none";
            for (const ename of grp.items)
              gBody.appendChild(makeEntBtn(ename));
            gToggle.addEventListener("click", () => {
              isOpen = !isOpen;
              gBody.style.display = isOpen ? "" : "none";
              gToggle.textContent = `${grp.label}（${grp.items.length}） ${isOpen ? "▾" : "▸"}`;
            });
            gWrap.append(gToggle, gBody);
            body.appendChild(gWrap);
          }
        } else {
          const sortedEntities = navPlan.flat;
          const shouldCollapseZero = sortedEntities.length > 6 && sortedEntities.some((e) => (entityCounts[e] ?? 0) > 0);
          const mainEntities = shouldCollapseZero ? sortedEntities.filter((e) => (entityCounts[e] ?? 0) > 0) : sortedEntities;
          const zeroEntities = shouldCollapseZero ? sortedEntities.filter((e) => (entityCounts[e] ?? 0) === 0) : [];
          const eBar = el("div", "oo-actions");
          for (const ename of mainEntities)
            eBar.appendChild(makeEntBtn(ename));
          body.appendChild(eBar);
          if (zeroEntities.length > 0) {
            const zWrap = el("div", "oo-collapse-wrap");
            const zToggle = el("button", "oo-btn oo-btn-subtle", `\uD83D\uDCC1 其他暂无记录的台账（${zeroEntities.length}） ▸`);
            zToggle.type = "button";
            const zBody = el("div", "oo-actions oo-collapse-body");
            zBody.style.display = "none";
            for (const ename of zeroEntities)
              zBody.appendChild(makeEntBtn(ename));
            let zOpen = false;
            zToggle.addEventListener("click", () => {
              zOpen = !zOpen;
              zBody.style.display = zOpen ? "" : "none";
              zToggle.textContent = `\uD83D\uDCC1 其他暂无记录的台账（${zeroEntities.length}） ${zOpen ? "▾" : "▸"}`;
            });
            zWrap.append(zToggle, zBody);
            body.appendChild(zWrap);
          }
        }
      }
    }
    if (!isPublicPortal) {
      renderRoleRepliesSection(el, body, card, state, { renderWorkItemAction, render });
      renderRoleInboxSection(el, body, card, { renderWorkItemAction, showEmpty: true });
    }
  }
  function renderMailboxPayload(body, card) {
    const p = card.payload || {};
    const target = p.target || {};
    const inbox = p.inbox || {};
    const history = p.history || {};
    const fieldLabels = p.field_labels && typeof p.field_labels === "object" ? p.field_labels : {};
    const roleLabels = p.role_labels && typeof p.role_labels === "object" ? p.role_labels : {};
    const activeItems = Array.isArray(inbox.items) ? inbox.items : [];
    const histItems = Array.isArray(history.items) ? history.items : [];
    const myAndPoolItems = activeItems.filter((w) => w.bucket !== "others");
    const otherItems = activeItems.filter((w) => w.bucket === "others");
    const myOpenCount = myAndPoolItems.filter((w) => w.status === "OPEN").length;
    const myInProgCount = myAndPoolItems.filter((w) => w.status === "IN_PROGRESS").length;
    const infoBar = el("div", "oo-item-top");
    const trustText = target.trust === "counterparty" ? "外部协作者终端（沙盘演练）" : "外部协同终端";
    infoBar.appendChild(el("span", "oo-badge oo-badge-mailbox", trustText));
    infoBar.appendChild(el("span", "", `当前与我相关：待认领 ${myOpenCount} · 进行中 ${myInProgCount}`));
    body.appendChild(infoBar);
    const tabBar = el("div", "oo-tabs");
    const tabActive = el("button", "oo-tab oo-tab-active", `待办任务（${myAndPoolItems.length}）`);
    tabActive.type = "button";
    const tabHist = el("button", "oo-tab", `我的已办（${histItems.length}）`);
    tabHist.type = "button";
    tabBar.append(tabActive, tabHist);
    body.appendChild(tabBar);
    const activePane = el("div", "oo-mailbox-pane");
    const histPane = el("div", "oo-mailbox-pane");
    histPane.style.display = "none";
    const renderPayloadKv = (container, payloadObj, extraLabels = null) => {
      if (!payloadObj || typeof payloadObj !== "object")
        return;
      const entries = Object.entries(payloadObj).filter(([, v]) => v !== "" && v !== null && v !== undefined);
      if (entries.length === 0)
        return;
      const kv = el("div", "oo-kv oo-kv-badges");
      const mbSid = card.session_id || state.activeSessionId;
      for (const [k, v] of entries) {
        const lbl = formatFieldLabel(k, extraLabels && extraLabels[k] || "", fieldLabels);
        if (isAttachmentRefObj(v)) {
          const wrap = el("span", "oo-badge");
          wrap.appendChild(el("span", "", `${lbl}：`));
          wrap.appendChild(renderAttachmentChipWithCtx({ documentRef, root, state, el, bridge, setBanner }, v, mbSid));
          kv.appendChild(wrap);
          continue;
        }
        const valStr = ENUM_VALUE_FIELDS.has(k) && typeof v === "string" ? formatStatus(v) : typeof v === "object" ? JSON.stringify(v) : formatValue(v, k);
        const pillCls = semanticPillClass(k, v);
        kv.appendChild(el("span", pillCls || "oo-badge", `${lbl}：${valStr}`));
      }
      container.appendChild(kv);
    };
    const renderMailboxCardItem = (wi) => {
      const box = el("div", "oo-item");
      const top = el("div", "oo-item-top");
      top.appendChild(el("span", "oo-badge oo-badge-mailbox", wi.item_id || "任务"));
      if (wi.urgent)
        top.appendChild(el("span", "oo-pill oo-pill-danger", "\uD83D\uDD25 紧急"));
      const stCls = wi.status === "IN_PROGRESS" ? "oo-pill oo-pill-info" : "oo-pill oo-pill-warn";
      top.appendChild(el("span", stCls, formatStatus(wi.status || "OPEN")));
      const fromDisp = wi.from_role_label || formatRoleLabel(wi.from_role, roleLabels);
      if (fromDisp)
        top.appendChild(el("span", "", `派单方：${fromDisp}`));
      if (wi.assignee_actor_id)
        top.appendChild(el("span", "oo-badge", `指定：${wi.assignee_label || wi.assignee_actor_id}`));
      if (wi.claimed_by)
        top.appendChild(el("span", "oo-badge oo-badge-warn", `认领人：${wi.claimed_by_label || wi.claimed_by}`));
      box.appendChild(top);
      if (wi.summary)
        box.appendChild(el("div", "", wi.summary));
      renderPayloadKv(box, wi.payload, wi.payload_field_labels || wi.result_field_labels);
      if (Array.isArray(wi.actions) && wi.actions.length > 0) {
        const bar = el("div", "oo-actions");
        const qBtn = buildQuickApproveButton(el, wi, card.session_id || state.activeSessionId, invokeServerTool);
        if (qBtn)
          bar.appendChild(qBtn);
        for (const act of wi.actions)
          bar.appendChild(renderWorkItemAction(act, box, wi.result_schema || null));
        box.appendChild(bar);
      }
      return box;
    };
    if (myAndPoolItems.length === 0) {
      activePane.appendChild(el("div", "oo-kv", "当前没有指派给您或可抢单的派单任务"));
    } else {
      mountMailboxAssigneeList(el, clearNode, activePane, myAndPoolItems, renderMailboxCardItem);
    }
    if (otherItems.length > 0) {
      const othWrap = el("div", "oo-collapse-wrap");
      const othToggle = el("button", "oo-btn", `\uD83D\uDC65 同事已指派/处理中的任务（${otherItems.length}） ▸`);
      othToggle.type = "button";
      const othBody = el("div", "oo-collapse-body");
      othBody.style.display = "none";
      for (const wi of otherItems)
        othBody.appendChild(renderMailboxCardItem(wi));
      let othOpen = false;
      othToggle.addEventListener("click", () => {
        othOpen = !othOpen;
        othBody.style.display = othOpen ? "" : "none";
        othToggle.textContent = `\uD83D\uDC65 同事已指派/处理中的任务（${otherItems.length}） ${othOpen ? "▾" : "▸"}`;
      });
      othWrap.append(othToggle, othBody);
      activePane.appendChild(othWrap);
    }
    if (histItems.length === 0) {
      histPane.appendChild(el("div", "oo-kv", "暂无本人已提交的回执或退回记录"));
    } else {
      for (const h of histItems) {
        const box = el("div", "oo-item");
        const top = el("div", "oo-item-top");
        top.appendChild(el("span", "oo-badge oo-badge-mailbox", h.item_id || "历史任务"));
        const stCls = h.status === "REJECTED" ? "oo-badge oo-badge-danger" : h.status === "CANCELLED" ? "oo-badge" : "oo-badge oo-badge-ok";
        top.appendChild(el("span", stCls, formatStatus(h.status || "COMPLETED")));
        const fromDisp = h.from_role_label || formatRoleLabel(h.from_role, roleLabels);
        if (fromDisp)
          top.appendChild(el("span", "", `派单方：${fromDisp}`));
        box.appendChild(top);
        if (h.summary)
          box.appendChild(el("div", "", h.summary));
        const hRpVals = h.result_payload && typeof h.result_payload === "object" ? Object.values(h.result_payload).map((v) => String(v ?? "").trim()) : [];
        const dupHRes = h.resolution && hRpVals.includes(String(h.resolution).trim());
        if (h.resolution && !dupHRes) {
          box.appendChild(el("div", "oo-kv", `${h.status === "CANCELLED" ? "取消原因" : "我的回执"}：${h.resolution}`));
        }
        renderPayloadKv(box, h.result_payload, h.result_field_labels);
        histPane.appendChild(box);
      }
    }
    tabActive.addEventListener("click", () => {
      tabActive.classList.add("oo-tab-active");
      tabHist.classList.remove("oo-tab-active");
      activePane.style.display = "";
      histPane.style.display = "none";
    });
    tabHist.addEventListener("click", () => {
      tabHist.classList.add("oo-tab-active");
      tabActive.classList.remove("oo-tab-active");
      histPane.style.display = "";
      activePane.style.display = "none";
    });
    body.append(activePane, histPane);
  }
  function renderEntityPayload(body, card) {
    const p = card.payload || {};
    const sid = card.session_id || state.activeSessionId;
    if (p.view === "detail") {
      if (p.notice) {
        body.appendChild(el("div", "oo-status-banner", p.notice));
      }
      mountEntityPrintButton({ documentRef, root, state, el, bridge, setBanner }, body, card);
      if (p.fsm && p.fsm.transitions) {
        body.appendChild(el("div", "oo-sec-title", "业务状态流转"));
        const rail = el("div", "oo-fsm");
        const nextSet = new Set(p.fsm.legal_next || []);
        for (const st of Object.keys(p.fsm.transitions)) {
          const outEdges = Array.isArray(p.fsm.transitions[st]) ? p.fsm.transitions[st] : [];
          const isTerm = outEdges.length === 0;
          const isNegTerm = isTerm && /^(cancelled|canceled|rejected|revoked|terminated|resigned|laid_off|void|voided|refunded|deleted|disabled|aborted|failed)$/i.test(st);
          let cls = "oo-fsm-st";
          if (st === p.fsm.current)
            cls += " oo-fsm-cur";
          else if (nextSet.has(st) && !isNegTerm)
            cls += " oo-fsm-next";
          const suffix = st === p.fsm.current ? " ●" : nextSet.has(st) && !isTerm ? " →" : "";
          const badge = el("span", cls, formatStatus(st, p.state_labels) + suffix);
          badge.title = st;
          rail.appendChild(badge);
        }
        body.appendChild(rail);
      }
      const receipts = Array.isArray(p.work_item_receipts) ? p.work_item_receipts : [];
      if (receipts.length > 0) {
        const latest = receipts[0];
        const hasNegDec = Array.isArray(latest.fields) && latest.fields.some((rf) => rf && rf.value === false && /approv|accept|pass|agree|ok/i.test(String(rf.key || "")));
        const isRej = latest.status === "REJECTED" || hasNegDec;
        const box = el("div", isRej ? "oo-receipt-callout oo-receipt-callout-err" : "oo-receipt-callout");
        const rHead = el("div", "oo-receipt-head");
        const who = latest.claimed_by_label || latest.to_target_label || "协作者";
        const rTitle = latest.status === "REJECTED" ? `⚠ 收到退单回执（${who}）` : hasNegDec ? `⚠ 最新协作回执（${who} · 已驳回）` : `✅ 最新协作回执（${who} · ${formatStatus(latest.status)}）`;
        rHead.appendChild(el("span", "", rTitle));
        if (latest.item_id)
          rHead.appendChild(el("span", "oo-badge", latest.item_id));
        box.appendChild(rHead);
        const rKv = el("div", "oo-kv oo-kv-badges");
        if (Array.isArray(latest.fields) && latest.fields.length > 0) {
          for (const rf of latest.fields) {
            if (isAttachmentRefObj(rf.value)) {
              const wrap = el("span", "oo-badge");
              wrap.appendChild(el("span", "", `${formatFieldLabel(rf.key, rf.label)}：`));
              wrap.appendChild(renderAttachmentChipWithCtx({ documentRef, root, state, el, bridge, setBanner }, rf.value, sid));
              rKv.appendChild(wrap);
            } else {
              rKv.appendChild(el("span", "oo-badge", `${formatFieldLabel(rf.key, rf.label)}：${formatValue(rf.value, rf.key)}`));
            }
          }
        } else if (latest.resolution) {
          rKv.textContent = latest.resolution;
        }
        box.appendChild(rKv);
        const hasPrefillAction = Array.isArray(p.available_actions) && p.available_actions.some((a) => a && a.suggested_params && Object.keys(a.suggested_params).length > 0);
        if (!isRej && hasPrefillAction) {
          box.appendChild(el("div", "oo-receipt-hint", "提示：点击下方相关操作按钮时，系统已自动带入以上回执内容，核对后直接提交即可。"));
        }
        body.appendChild(box);
      }
      body.appendChild(el("div", "oo-sec-title", "详细信息"));
      const grid = el("div", "oo-grid");
      const entLabels = p.entity_labels && typeof p.entity_labels === "object" ? p.entity_labels : {};
      const detailRoleLabels = p.role_labels && typeof p.role_labels === "object" ? p.role_labels : {};
      const detailActorLabels = p.actor_labels && typeof p.actor_labels === "object" ? p.actor_labels : {};
      const mapActorOrRole = (fname, rawV) => {
        if (typeof rawV !== "string" || !rawV)
          return null;
        if (fname === "from_role" || fname === "reply_role" || fname === "to_target") {
          return formatRoleLabel(rawV, detailRoleLabels);
        }
        if (Object.prototype.hasOwnProperty.call(detailActorLabels, rawV)) {
          return String(detailActorLabels[rawV]);
        }
        if (/^(?:human|organ|agent_ext|mailbox|m0):/.test(rawV)) {
          const tail = rawV.split(":")[1] || rawV;
          return formatRoleLabel(tail, detailRoleLabels);
        }
        return null;
      };
      const detailFields = Array.isArray(p.fields) ? p.fields : [];
      const amtTotalField = detailFields.find((f) => f.name === "amount_total");
      const amtTotalNum = amtTotalField ? _extractNumericAmount(amtTotalField.value) : null;
      for (const f of detailFields) {
        if (isHiddenNoiseField(f.name, f.value))
          continue;
        if (f.name === "price" && amtTotalNum !== null) {
          const pNum = _extractNumericAmount(f.value);
          if (pNum !== null && Math.abs(pNum - amtTotalNum) < 0.000001)
            continue;
        }
        const kv = el("div", "oo-kv");
        const kRow = el("div", "oo-kv-k");
        const fLabel = formatFieldLabel(f.name, f.label);
        const kSpan = el("span", "", fLabel);
        if (f.masked)
          kSpan.title = `${fLabel}（已脱敏保护）`;
        else if (fLabel !== f.name)
          kSpan.title = fLabel;
        kRow.appendChild(kSpan);
        if (f.masked)
          kRow.appendChild(el("span", "oo-badge oo-badge-mask", "\uD83D\uDD12 已脱敏"));
        if (f.rls)
          kRow.appendChild(el("span", "oo-badge", "数据范围"));
        if (f.ref_target) {
          const refDisp = f.ref_target_label || formatEntityLabel(f.ref_target, entLabels);
          const followIntent = !f.masked && f.value !== null && f.value !== undefined && String(f.value) !== "" ? (Array.isArray(card.interactions) ? card.interactions : []).find((it) => it && it.id === `follow_${f.name}_${f.value}`) : null;
          if (followIntent && followIntent.execution) {
            const refBtn = el("button", "oo-badge oo-ref-link", `关联 ${refDisp} ↗`);
            refBtn.type = "button";
            refBtn.addEventListener("click", () => invokeServerTool(followIntent.execution.tool, followIntent.execution.params || {}, `正在打开关联 ${refDisp}...`));
            kRow.appendChild(refBtn);
          } else {
            kRow.appendChild(el("span", "oo-badge", `关联 ${refDisp}`));
          }
        }
        kv.appendChild(kRow);
        const entStatusVal = p.fsm && p.fsm.current || (Array.isArray(p.fields) && p.fields.find((x) => x && x.name === "status")?.value || "");
        const sbSync = formatSandboxSyncDisplay(card.mode, f.name, f.value, entStatusVal);
        const mappedAR = !f.masked ? mapActorOrRole(f.name, f.value) : null;
        const valDisplay = sbSync ? sbSync.text : f.display_value ? String(f.display_value) : mappedAR ? mappedAR : f.choice_labels && f.value !== null && f.value !== undefined && f.choice_labels[String(f.value)] ? String(f.choice_labels[String(f.value)]) : ENUM_VALUE_FIELDS.has(f.name) && typeof f.value === "string" ? formatStatus(f.value, p.state_labels) : formatValue(f.value, f.name, fLabel);
        const vDiv = el("div", "oo-kv-v");
        const pillCls = sbSync ? sbSync.pillCls : semanticPillClass(f.name, f.value);
        if (!f.masked && isAttachmentRefObj(f.value)) {
          vDiv.appendChild(renderAttachmentChipWithCtx({ documentRef, root, state, el, bridge, setBanner }, f.value, sid));
        } else if (pillCls)
          vDiv.appendChild(el("span", pillCls, valDisplay));
        else
          vDiv.textContent = valDisplay;
        kv.appendChild(vDiv);
        grid.appendChild(kv);
      }
      body.appendChild(grid);
      const avail = Array.isArray(p.available_actions) ? p.available_actions : [];
      if (avail.length > 0) {
        body.appendChild(el("div", "oo-sec-title", "当前可执行操作"));
        const bar = el("div", "oo-actions");
        const entFormHost = el("div", "oo-inline-form-host");
        for (const a of avail) {
          const isDanger = a.style === "danger";
          const needsConfirm = isDanger || a.requires_confirm === true;
          const cls = isDanger ? "oo-btn oo-btn-danger" : a.style === "secondary" ? "oo-btn" : "oo-btn oo-btn-primary";
          const label = formatActionLabel(a.action, a.description);
          const btn = el("button", cls, isDanger ? `⚠ ${label}` : `⚡ ${label}`);
          btn.type = "button";
          btn.title = a.description || formatActionLabel(a.action);
          btn.addEventListener("click", () => {
            const schemaProps = a.input_schema && a.input_schema.properties ? Object.keys(a.input_schema.properties) : [];
            const prefill = a.prefill && typeof a.prefill === "object" ? a.prefill : { [p.primary_key_field]: p.primary_key };
            const suggested = a.suggested_params && typeof a.suggested_params === "object" ? a.suggested_params : {};
            const rlsLocks = card.actor && card.actor.rls_tags && typeof card.actor.rls_tags === "object" ? card.actor.rls_tags : {};
            const lockedKeys = new Set([...Object.keys(rlsLocks), ...Object.keys(prefill)]);
            const editableProps = schemaProps.filter((k) => !lockedKeys.has(k));
            if (editableProps.length > 0) {
              clearNode(entFormHost);
              const fEl = buildSchemaForm({
                sessionId: sid,
                targetName: a.action,
                displayLabel: label,
                readonly: false,
                inputSchema: a.input_schema,
                initialParams: { ...suggested, ...prefill },
                lockedFields: { ...rlsLocks, ...prefill },
                description: a.description,
                requiresConfirm: needsConfirm,
                actionStyle: a.style || null,
                mode: card.mode || "live",
                onClose: () => clearNode(entFormHost)
              });
              entFormHost.appendChild(fEl);
              if (typeof fEl.scrollIntoView === "function")
                fEl.scrollIntoView({ behavior: "smooth", block: "nearest" });
            } else {
              executeWriteAction({ sessionId: sid, action: a.action, params: prefill, niceLabel: label, directCommit: !needsConfirm });
            }
          });
          bar.appendChild(btn);
        }
        body.appendChild(bar);
        body.appendChild(entFormHost);
      }
      const relTables = Array.isArray(p.related_tables) ? p.related_tables : [];
      if (relTables.length > 0) {
        body.appendChild(el("div", "oo-sec-title", "关联业务单据"));
        const tabBar = el("div", "oo-tabs");
        const tabPanel = el("div", "oo-tab-panel");
        const relMemKey = `${p.entity_type || ""}:${p.primary_key ?? ""}`;
        let activeIdx = Number(state.activeRelTabByKey.get(relMemKey) || 0);
        if (activeIdx < 0 || activeIdx >= relTables.length)
          activeIdx = 0;
        const renderChildPanel = (idx) => {
          activeIdx = idx;
          state.activeRelTabByKey.set(relMemKey, idx);
          clearNode(tabPanel);
          const t = relTables[idx];
          if (!t)
            return;
          const tRows = Array.isArray(t.rows) ? t.rows : [];
          const tCols = filterRedundantAliasColumns((Array.isArray(t.columns) ? t.columns : []).filter((c) => !isHiddenNoiseField(c.name, null)), tRows);
          const tRefLabels = t.ref_labels && typeof t.ref_labels === "object" ? t.ref_labels : {};
          const tDispName = formatEntityLabel(t.entity_type, { [t.entity_type]: t.label });
          if (tRows.length === 0) {
            tabPanel.appendChild(el("div", "oo-kv", `暂无关联的 ${tDispName} 记录`));
            return;
          }
          const tbl2 = el("table", "oo-table oo-table-related");
          const thead2 = documentRef.createElement("thead");
          const trH2 = documentRef.createElement("tr");
          for (const c of tCols) {
            const colLabel = formatFieldLabel(c.name, c.label);
            const th = el("th", "", c.masked ? `\uD83D\uDD12 ${colLabel}` : colLabel);
            th.title = c.masked ? `${colLabel}（已脱敏保护）` : colLabel !== c.name ? colLabel : "";
            trH2.appendChild(th);
          }
          thead2.appendChild(trH2);
          tbl2.appendChild(thead2);
          const tbody2 = documentRef.createElement("tbody");
          const cEntity = t.entity_type;
          const cPk = t.primary_key_field || (tCols[0] ? tCols[0].name : null);
          for (const r of tRows) {
            const tr = documentRef.createElement("tr");
            if (cEntity && cPk && r[cPk] !== undefined && r[cPk] !== null) {
              tr.className = "oo-row-clickable";
              tr.title = `点击查看 ${tDispName} · ${r[cPk]} 详情`;
              tr.addEventListener("click", () => {
                invokeServerTool("query_objects", { session_id: sid, entity: cEntity, where: { [cPk]: r[cPk] }, limit: 1 }, `正在打开 ${tDispName} · ${r[cPk]} 详情...`);
              });
            }
            for (const c of tCols) {
              const rawV = r[c.name];
              const mappedRef = !c.masked && tRefLabels[c.name] && rawV !== null && rawV !== undefined ? tRefLabels[c.name][String(rawV)] : null;
              const mappedChildAR = !c.masked ? mapActorOrRole(c.name, rawV) : null;
              const tStateLabels = t.state_labels && typeof t.state_labels === "object" ? t.state_labels : p.state_labels;
              const txt = mappedRef ? mappedRef : mappedChildAR ? mappedChildAR : c.choice_labels && rawV !== null && rawV !== undefined && c.choice_labels[String(rawV)] ? String(c.choice_labels[String(rawV)]) : ENUM_VALUE_FIELDS.has(c.name) && typeof rawV === "string" ? formatStatus(rawV, tStateLabels) : formatValue(rawV, c.name, c.label || "");
              const td = el("td", txt.length > 12 ? "oo-cell-wrap" : "");
              const pillCls = !mappedRef ? semanticPillClass(c.name, rawV) : "";
              if (pillCls)
                td.appendChild(el("span", pillCls, txt));
              else
                td.textContent = txt;
              if (txt.length > 12)
                td.title = txt;
              tr.appendChild(td);
            }
            tbody2.appendChild(tr);
          }
          tbl2.appendChild(tbody2);
          const wrapTbl = el("div", "oo-table-wrap");
          wrapTbl.appendChild(tbl2);
          tabPanel.appendChild(wrapTbl);
        };
        const tabBtns = [];
        relTables.forEach((t, idx) => {
          const tDispName = formatEntityLabel(t.entity_type, { [t.entity_type]: t.label });
          const tTitle = `${tDispName} (${t.count ?? 0})`;
          const tBtn = el("button", idx === activeIdx ? "oo-tab oo-tab-active" : "oo-tab", tTitle);
          tBtn.type = "button";
          tBtn.title = tDispName;
          tBtn.addEventListener("click", () => {
            tabBtns.forEach((b, j) => {
              if (j === idx)
                b.classList.add("oo-tab-active");
              else
                b.classList.remove("oo-tab-active");
            });
            renderChildPanel(idx);
          });
          tabBtns.push(tBtn);
          tabBar.appendChild(tBtn);
        });
        body.appendChild(tabBar);
        body.appendChild(tabPanel);
        renderChildPanel(activeIdx);
      }
      return;
    }
    if (p.view === "aggregate") {
      body.appendChild(el("div", "oo-sec-title", "汇总指标"));
      const grid = el("div", "oo-grid");
      for (const m of p.metrics || []) {
        const kv = el("div", "oo-kv");
        kv.appendChild(el("div", "oo-kv-k", m.key));
        kv.appendChild(el("div", "oo-kv-v", formatValue(m.value, m.field || m.key)));
        grid.appendChild(kv);
      }
      body.appendChild(grid);
      return;
    }
    const entityName = p.entity_type || p.entity;
    const entityDisplayLabel = formatEntityLabel(entityName, { [entityName]: p.entity_label });
    const appliedFilters = p.applied_filters && typeof p.applied_filters === "object" ? p.applied_filters : {};
    const curSearch = String(p.search || "");
    const curOrderBy = Array.isArray(p.order_by) ? p.order_by : [];
    const curLimit = Number(p.limit || 20);
    const curOffset = Number(p.offset || 0);
    const refLabels = p.ref_labels && typeof p.ref_labels === "object" ? p.ref_labels : {};
    const requeryTable = (overrides = {}) => {
      const nextWhere = overrides.where !== undefined ? overrides.where : { ...appliedFilters };
      const nextSearch = overrides.search !== undefined ? overrides.search : curSearch;
      const nextOrderBy = overrides.order_by !== undefined ? overrides.order_by : curOrderBy;
      const nextOffset = overrides.offset !== undefined ? overrides.offset : 0;
      const args = {
        session_id: sid,
        entity: entityName,
        where: nextWhere,
        order_by: nextOrderBy,
        limit: curLimit,
        offset: nextOffset,
        view_mode: "table"
      };
      if (nextSearch)
        args.search = nextSearch;
      invokeServerTool("query_objects", args, `正在查询 ${entityDisplayLabel}...`);
    };
    if (entityName) {
      const toolbar = el("form", "oo-toolbar");
      const searchInp = el("input", "oo-input oo-search-input");
      searchInp.type = "text";
      searchInp.value = curSearch;
      searchInp.placeholder = `搜索 ${entityDisplayLabel}（编号、名称、关联对象…）`;
      searchInp.setAttribute("data-oo-table-search", "true");
      const searchBtn = el("button", "oo-btn oo-btn-primary", "\uD83D\uDD0D 搜索");
      searchBtn.type = "submit";
      toolbar.append(searchInp, searchBtn);
      if (curSearch || Object.keys(appliedFilters).length > 0 || curOrderBy.length > 0) {
        const resetBtn = el("button", "oo-btn", "重置");
        resetBtn.type = "button";
        resetBtn.addEventListener("click", () => requeryTable({ where: {}, search: "", order_by: [], offset: 0 }));
        toolbar.appendChild(resetBtn);
      }
      toolbar.addEventListener("submit", (ev) => {
        if (ev && typeof ev.preventDefault === "function")
          ev.preventDefault();
        requeryTable({ search: String(searchInp.value || "").trim(), offset: 0 });
      });
      body.appendChild(toolbar);
      const facets = Array.isArray(p.filter_facets) ? p.filter_facets : [];
      const actorRls = card.actor && card.actor.rls_tags && typeof card.actor.rls_tags === "object" ? card.actor.rls_tags : {};
      for (const facet of facets) {
        if (!facet || !facet.field || !Array.isArray(facet.values) || facet.values.length === 0)
          continue;
        if (Object.prototype.hasOwnProperty.call(actorRls, facet.field))
          continue;
        const fRow = el("div", "oo-facet-row");
        fRow.appendChild(el("span", "oo-facet-label", `${formatFieldLabel(facet.field, facet.label)}：`));
        const curVal = appliedFilters[facet.field];
        const allBtn = el("button", curVal === undefined ? "oo-btn oo-btn-on" : "oo-btn", "全部");
        allBtn.type = "button";
        allBtn.addEventListener("click", () => {
          const nw = { ...appliedFilters };
          delete nw[facet.field];
          requeryTable({ where: nw, offset: 0 });
        });
        fRow.appendChild(allBtn);
        for (const v of facet.values) {
          const active = curVal !== undefined && String(curVal) === String(v);
          const colSpec = (Array.isArray(p.columns) ? p.columns : []).find((c) => c.name === facet.field);
          const lblMap = colSpec && colSpec.choice_labels || p.state_labels || null;
          const vBtn = el("button", active ? "oo-btn oo-btn-on" : "oo-btn", formatStatus(v, lblMap));
          vBtn.type = "button";
          vBtn.addEventListener("click", () => {
            const nw = { ...appliedFilters };
            if (active)
              delete nw[facet.field];
            else
              nw[facet.field] = v;
            requeryTable({ where: nw, offset: 0 });
          });
          fRow.appendChild(vBtn);
        }
        body.appendChild(fRow);
      }
    }
    const rows = Array.isArray(p.rows) ? p.rows : [];
    const pkFieldInit = p.primary_key_field || (Array.isArray(p.columns) && p.columns[0] ? p.columns[0].name : "");
    const cols = filterRedundantAliasColumns((Array.isArray(p.columns) ? p.columns : []).filter((c) => !isHiddenNoiseField(c.name, null)), rows, pkFieldInit);
    const createBar = renderEntityTableCreateButtons(el, p.create_actions, sid, { invokeServerTool, executeWriteAction });
    if (createBar)
      body.appendChild(createBar);
    mountTableExportImportBar({ documentRef, root, state, el, bridge, setBanner }, body, card, { requeryTable });
    const rowActionsMap = p.row_actions && typeof p.row_actions === "object" ? p.row_actions : {};
    const hasRowActions = Object.values(rowActionsMap).some((arr) => Array.isArray(arr) && arr.length > 0);
    if (rows.length === 0) {
      body.appendChild(el("div", "oo-kv", "暂无匹配记录"));
      return;
    }
    const tbl = el("table", cols.length <= 10 ? "oo-table oo-table-entity oo-table-compact" : "oo-table oo-table-entity");
    const thead = documentRef.createElement("thead");
    const trH = documentRef.createElement("tr");
    const activeSort = curOrderBy[0] || "";
    for (const c of cols) {
      const colLabel = formatFieldLabel(c.name, c.label);
      const isAsc = activeSort === c.name;
      const isDesc = activeSort === `-${c.name}`;
      const sortable = Boolean(entityName && !c.masked && c.type !== "dict" && c.type !== "list");
      const sortArrow = isAsc ? " ▲" : isDesc ? " ▼" : sortable ? " ⇅" : "";
      const thText = (c.masked ? `\uD83D\uDD12 ${colLabel}` : colLabel) + sortArrow;
      const th = el("th", sortable ? "oo-th-sort" : "", thText);
      th.title = sortable ? `点击按「${colLabel}」排序` : c.masked ? `${colLabel}（已脱敏保护）` : colLabel;
      if (sortable) {
        th.addEventListener("click", () => {
          const nextSort = isAsc ? `-${c.name}` : c.name;
          requeryTable({ order_by: [nextSort], offset: 0 });
        });
      }
      trH.appendChild(th);
    }
    if (hasRowActions)
      trH.appendChild(el("th", "oo-wb-act-col", "操作"));
    thead.appendChild(trH);
    tbl.appendChild(thead);
    const tbody = documentRef.createElement("tbody");
    const pkField = p.primary_key_field || (cols[0] ? cols[0].name : null);
    for (const r of rows) {
      const tr = documentRef.createElement("tr");
      if (entityName && pkField && r[pkField] !== undefined && r[pkField] !== null) {
        tr.className = "oo-row-clickable";
        tr.title = `点击查看 ${r[pkField]} 详情`;
        tr.addEventListener("click", () => {
          invokeServerTool("query_objects", { session_id: sid, entity: entityName, where: { [pkField]: r[pkField] }, limit: 1 }, `正在打开 ${r[pkField]} 详情...`);
        });
      }
      const tblRoleLabels = p.role_labels && typeof p.role_labels === "object" ? p.role_labels : {};
      const tblActorLabels = p.actor_labels && typeof p.actor_labels === "object" ? p.actor_labels : {};
      for (const c of cols) {
        const rawV = r[c.name];
        const mappedRef = !c.masked && refLabels[c.name] && rawV !== null && rawV !== undefined ? refLabels[c.name][String(rawV)] : null;
        const mappedTblAR = !c.masked && typeof rawV === "string" && rawV ? c.name === "from_role" || c.name === "reply_role" || c.name === "to_target" ? formatRoleLabel(rawV, tblRoleLabels) : Object.prototype.hasOwnProperty.call(tblActorLabels, rawV) ? String(tblActorLabels[rawV]) : /^(?:human|organ|agent_ext|mailbox|m0):/.test(rawV) ? formatRoleLabel(rawV.split(":")[1] || rawV, tblRoleLabels) : null : null;
        const txt = mappedRef ? mappedRef : mappedTblAR ? mappedTblAR : c.choice_labels && rawV !== null && rawV !== undefined && c.choice_labels[String(rawV)] ? String(c.choice_labels[String(rawV)]) : ENUM_VALUE_FIELDS.has(c.name) && typeof rawV === "string" ? formatStatus(rawV, p.state_labels) : formatValue(rawV, c.name, c.label || "");
        const td = el("td", txt.length > 16 ? "oo-cell-wrap" : "");
        const pillCls = !mappedRef ? semanticPillClass(c.name, rawV) : "";
        if (!c.masked && isAttachmentRefObj(rawV)) {
          td.appendChild(renderAttachmentChipWithCtx({ documentRef, root, state, el, bridge, setBanner }, rawV, sid));
        } else if (pillCls)
          td.appendChild(el("span", pillCls, txt));
        else
          td.textContent = txt;
        if (txt.length > 16)
          td.title = txt;
        tr.appendChild(td);
      }
      if (hasRowActions) {
        const pkStr = pkField && r[pkField] !== undefined && r[pkField] !== null ? String(r[pkField]) : "";
        const actTd = el("td", "oo-wb-act-cell");
        if (pkStr && Array.isArray(rowActionsMap[pkStr]) && rowActionsMap[pkStr].length > 0) {
          actTd.appendChild(renderRowActionButtons(el, rowActionsMap[pkStr], pkStr, sid, { invokeServerTool, executeWriteAction }));
        }
        tr.appendChild(actTd);
      }
      tbody.appendChild(tr);
    }
    tbl.appendChild(tbody);
    const tblWrap = el("div", "oo-table-wrap");
    tblWrap.appendChild(tbl);
    body.appendChild(tblWrap);
    attachTableScrollCue(el, tblWrap);
    if (entityName && (curOffset > 0 || p.has_more)) {
      const pager = el("div", "oo-actions");
      const pageNum = Math.floor(curOffset / curLimit) + 1;
      const prevBtn = el("button", "oo-btn", "← 上一页");
      prevBtn.type = "button";
      prevBtn.disabled = curOffset <= 0;
      prevBtn.addEventListener("click", () => requeryTable({ offset: Math.max(0, curOffset - curLimit) }));
      const nextBtn = el("button", "oo-btn", "下一页 →");
      nextBtn.type = "button";
      nextBtn.disabled = !p.has_more;
      nextBtn.addEventListener("click", () => requeryTable({ offset: curOffset + curLimit }));
      pager.append(prevBtn, el("span", "oo-badge", `第 ${pageNum} 页`), nextBtn);
      body.appendChild(pager);
    }
  }
  function renderServicePayload(body, card) {
    return renderServicePayloadWithCtx({ documentRef, state, el, clearNode, buildSchemaForm }, body, card);
  }
  function renderCard(card) {
    const wrap = el("div", "oo-card-wrap" + (card.mode === "sandbox" ? " oo-sandbox" : ""));
    wrap.setAttribute("data-oo-card-type", card.card_type);
    wrap.setAttribute("data-oo-card-mode", card.mode || "live");
    const navigateToHistoryIdx = (idx) => {
      const target = state.history[idx];
      if (!target)
        return;
      const isStale = (target._ooWriteGen ?? 0) < (state.writeGeneration || 0);
      const mustRefreshHome = target.card_type === "role" || target.card_type === "mailbox";
      state.history = state.history.slice(0, idx);
      state.banner = null;
      if ((isStale || mustRefreshHome) && target.session_id) {
        if (target.card_type === "entity" && target.payload?.view === "detail" && target.payload?.entity_type && target.payload?.primary_key_field && target.payload?.primary_key !== undefined) {
          return invokeServerTool("query_objects", {
            session_id: target.session_id,
            entity: target.payload.entity_type,
            where: { [target.payload.primary_key_field]: target.payload.primary_key }
          }, "正在刷新最新单据状态...", { replaceTop: true });
        }
        if (target.card_type === "entity" && target.payload?.view === "table" && target.payload?.entity_type) {
          return invokeServerTool("query_objects", { session_id: target.session_id, entity: target.payload.entity_type, limit: 20, view_mode: "table" }, "正在刷新最新列表...", { replaceTop: true });
        }
        if (target.card_type === "role") {
          return invokeServerTool("get_role_handbook", { session_id: target.session_id }, "正在刷新工作台...", { replaceTop: true });
        }
        if (target.card_type === "mailbox") {
          return invokeServerTool("work_items", { session_id: target.session_id, op: "inbox" }, "正在刷新收件箱...", { replaceTop: true });
        }
      }
      state.currentCard = target;
      render();
    };
    const head = el("div", "oo-head");
    if (state.history.length > 0) {
      const backBtn = el("button", "oo-btn", "← 返回");
      backBtn.type = "button";
      backBtn.addEventListener("click", () => navigateToHistoryIdx(state.history.length - 1));
      head.appendChild(backBtn);
    }
    const isPublicCard = Boolean(card.actor && card.actor.role === "__public__");
    const isSituationHome = Boolean(card.card_type === "role" && !isPublicCard && card.payload && card.payload.dashboard && typeof card.payload.dashboard === "object");
    const suppressRedundantChrome = Boolean(isSituationHome && (state.hideSessionBar && card.mode !== "sandbox" || !state.hideSessionBar && state.sessions.length > 0));
    const actor = card.actor || {};
    const cardPayload = card.payload || {};
    const cardRoleLabels = cardPayload.role_labels && typeof cardPayload.role_labels === "object" ? cardPayload.role_labels : {};
    if (!suppressRedundantChrome) {
      head.appendChild(el("span", `oo-badge oo-badge-${card.card_type}`, isPublicCard ? "自助服务" : CARD_TYPE_LABELS[card.card_type] || card.card_type));
      head.appendChild(el("span", "oo-title", card.title || CARD_TYPE_LABELS[card.card_type] || "业务卡片"));
      if (!isPublicCard && actor.display_name) {
        head.appendChild(el("span", "oo-actor-chip", `${actor.actor_type === "agent" ? "\uD83E\uDD16" : "\uD83D\uDC64"} ${actor.display_name}`));
      }
      if (!isPublicCard && !(state.hideSessionBar && card.mode !== "sandbox")) {
        head.appendChild(el("span", card.mode === "sandbox" ? "oo-badge oo-badge-sandbox" : "oo-badge oo-badge-live", card.mode === "sandbox" ? "沙盘模式" : "正式库"));
      }
    }
    const btnJson = el("button", "oo-btn oo-btn-subtle", "原始数据");
    btnJson.type = "button";
    btnJson.title = "查看/隐藏原始结构化数据";
    if (!isPublicCard && state.showDebugJson)
      head.appendChild(btnJson);
    if (!suppressRedundantChrome || head.children.length > 0)
      wrap.appendChild(head);
    if (state.history.length > 0 && !isPublicCard) {
      const bc = el("div", "oo-breadcrumbs");
      const hLen = state.history.length;
      const visibleIndices = hLen <= 4 ? state.history.map((_, i) => i) : [0, -1, hLen - 2, hLen - 1];
      for (const idx of visibleIndices) {
        if (idx === -1) {
          bc.appendChild(el("span", "oo-crumb-ellipsis", "…"));
          bc.appendChild(el("span", "oo-crumb-sep", "›"));
          continue;
        }
        const hCard = state.history[idx];
        const shortT = (hCard.title || CARD_TYPE_LABELS[hCard.card_type] || "上级").replace(/\s*·\s*上岗工作台$/, "");
        const cBtn = el("button", "oo-crumb-btn", shortT);
        cBtn.type = "button";
        cBtn.addEventListener("click", () => navigateToHistoryIdx(idx));
        bc.appendChild(cBtn);
        bc.appendChild(el("span", "oo-crumb-sep", "›"));
      }
      bc.appendChild(el("span", "oo-crumb-cur", card.title || CARD_TYPE_LABELS[card.card_type] || "当前"));
      wrap.appendChild(bc);
    }
    const sub = el("div", "oo-subbar");
    const ontoDisp = cardPayload.ontology_label || card.ontology || "";
    const roleDisplay = formatRoleLabel(actor.role, cardRoleLabels) || formatActorRole(actor.role);
    const subLeft = roleDisplay ? `${ontoDisp} · ${roleDisplay}` : ontoDisp;
    if (!(isPublicCard && card.title && card.title === subLeft)) {
      sub.appendChild(el("span", "", subLeft));
    } else {
      const hasPublicWrites = Boolean(cardPayload.shortcuts && Array.isArray(cardPayload.shortcuts.write_ops) && cardPayload.shortcuts.write_ops.length > 0);
      sub.appendChild(el("span", "", hasPublicWrites ? "面向外部客户与访客的对外公开服务窗口" : "面向社会公众与外部单位的只读公开信息查询"));
    }
    if (actor.actor_type === "agent" && !isPublicCard) {
      sub.appendChild(el("span", "oo-badge oo-badge-role", "\uD83E\uDD16 数字员工"));
    }
    if (actor.rls_tags && Object.keys(actor.rls_tags).length > 0) {
      const rlsLabels = (actor.rls_labels && typeof actor.rls_labels === "object" ? actor.rls_labels : null) || (cardPayload.field_labels && typeof cardPayload.field_labels === "object" ? cardPayload.field_labels : null);
      const rlsValLabels = actor.rls_value_labels && typeof actor.rls_value_labels === "object" ? actor.rls_value_labels : {};
      const rlsText = Object.entries(actor.rls_tags).map(([k, v]) => `${formatFieldLabel(k, rlsLabels && rlsLabels[k] || "", rlsLabels)}：${rlsValLabels[k] || formatStatus(v)}`).join("，");
      sub.appendChild(el("span", "oo-badge", `数据范围：${rlsText}`));
    }
    if (card.subtitle) {
      const dupMeta = card.ontology && card.subtitle.includes(card.ontology) && (card.subtitle.includes("LIVE") || card.subtitle.includes("SANDBOX")) || actor.display_name && (card.subtitle === `操作员：${actor.display_name}` || card.subtitle === `经办人：${actor.display_name}`) || isPublicCard && card.subtitle.startsWith("操作员：");
      if (!dupMeta)
        sub.appendChild(el("span", "", formatSubtitle(card.subtitle, cardPayload.state_labels || null)));
    }
    if (card.session_id) {
      const isMailbox = card.card_type === "mailbox";
      const isRoleHome = card.card_type === "role";
      const subActions = el("div", "oo-actions oo-actions-inline");
      subActions.style.marginLeft = "auto";
      if (card.mode === "sandbox" && !isPublicCard) {
        const resetHost = el("span", "oo-sandbox-reset-confirm");
        const renderResetIdle = () => {
          clearNode(resetHost);
          const resetBtn = el("button", "oo-btn oo-btn-warn-subtle", "\uD83E\uDDF9 重置沙盘");
          resetBtn.type = "button";
          resetBtn.setAttribute("data-oo-reset-sandbox", "1");
          resetBtn.title = "清空当前沙盘演练改动，恢复为当前正式库最新快照（不影响正式数据）";
          resetBtn.addEventListener("click", () => {
            clearNode(resetHost);
            resetHost.appendChild(el("span", "", "确认清空沙盘改动并恢复为当前正式库最新快照？"));
            const okBtn = el("button", "oo-btn oo-btn-danger", "确认重置");
            okBtn.type = "button";
            okBtn.setAttribute("data-oo-confirm-reset-sandbox", "1");
            okBtn.addEventListener("click", () => {
              state.history = [];
              return invokeServerTool("world_ops", { session_id: card.session_id, op: "reset_sandbox", ui_initiated: true }, "正在同步正式库最新快照到沙盘...", { replaceTop: true, successToast: "✓ 已同步为当前正式库最新快照（沙盘独立演练，不影响正式数据）" });
            });
            const cancelBtn = el("button", "oo-btn", "取消");
            cancelBtn.type = "button";
            cancelBtn.addEventListener("click", renderResetIdle);
            resetHost.append(okBtn, cancelBtn);
          });
          resetHost.appendChild(resetBtn);
        };
        renderResetIdle();
        subActions.appendChild(resetHost);
      }
      const isDirectChildOfHome = !isMailbox && !isRoleHome && state.history.length === 1 && state.history[0] && (state.history[0].card_type === "role" || state.history[0].card_type === "mailbox");
      if (!isDirectChildOfHome) {
        const wbBtn = el("button", "oo-btn", isMailbox ? "↻ 刷新收件箱" : isRoleHome ? "↻ 刷新工作台" : "\uD83C\uDFE0 返回工作台");
        wbBtn.type = "button";
        wbBtn.addEventListener("click", () => {
          if (!isMailbox && !isRoleHome)
            state.history = [];
          return isMailbox ? invokeServerTool("work_items", { session_id: card.session_id, op: "inbox" }, "正在刷新任务收件箱...") : invokeServerTool("get_role_handbook", { session_id: card.session_id }, "正在加载岗位工作台...");
        });
        subActions.appendChild(wbBtn);
      }
      if (subActions.children.length > 0)
        sub.appendChild(subActions);
    }
    if (!suppressRedundantChrome || card.mode === "sandbox")
      wrap.appendChild(sub);
    const body = el("div", "oo-body");
    const servicePhase = card.card_type === "service" && card.payload ? card.payload.phase : "";
    const isTopConfirm = (servicePhase === "dry_run_preview" || servicePhase === "committed") && Array.isArray(card.interactions) && card.interactions.length > 0;
    if (isTopConfirm) {
      const cardOb = Array.isArray(card.payload?.staged_outbox) ? card.payload.staged_outbox : [];
      const cardHasSyncReject = servicePhase === "committed" && cardOb.some((ob) => ob && ob.outbox_result && (ob.outbox_result.rejected || String(ob.outbox_result.outcome || "").startsWith("rejected")));
      const topBar = el("div", servicePhase === "committed" && !cardHasSyncReject ? "oo-confirm-bar oo-confirm-ok" : "oo-confirm-bar");
      const cardHasSandboxOb = card.mode === "sandbox" && cardOb.length > 0;
      topBar.appendChild(el("span", "oo-confirm-hint", cardHasSyncReject ? "对端已明确拒收并完成本地自动冲正/关单，可进入关联单据核对最终账目：" : servicePhase === "committed" && cardHasSandboxOb ? "\uD83E\uDDEA 沙盘演练已提交（外发指令已自动熔断，不会写入真实外部系统），可进入关联单据核对沙盘状态：" : servicePhase === "committed" ? "操作已提交生效，可直接进入关联单据继续下一步：" : cardHasSandboxOb ? "\uD83E\uDDEA 沙盘演练模式：确认后不会向真实外部系统写入，外部指令将被自动熔断：" : "核对下方变动无误后请点击确认："));
      const btnGroup = el("div", "oo-actions oo-actions-inline");
      for (const intent of card.interactions) {
        btnGroup.appendChild(renderWorkItemAction(intent, body));
      }
      topBar.appendChild(btnGroup);
      body.appendChild(topBar);
    }
    if (card.card_type === "role") {
      if (isSituationHome) {
        body.appendChild(renderSituationHome(el, card, state, {
          invokeServerTool,
          executeWriteAction,
          render,
          onToggleStaffQueue: () => counterChatCbs.toggleStaffQueue(),
          renderInboxSection: (hostEl, c) => renderRoleInboxSection(el, hostEl, c, { renderWorkItemAction, showEmpty: true }),
          renderRepliesSection: (hostEl, c) => renderRoleRepliesSection(el, hostEl, c, state, { renderWorkItemAction, render })
        }));
      } else {
        renderRolePayload(body, card);
      }
    } else if (card.card_type === "mailbox")
      renderMailboxPayload(body, card);
    else if (card.card_type === "entity")
      renderEntityPayload(body, card);
    else if (card.card_type === "service")
      renderServicePayload(body, card);
    if (!isTopConfirm && Array.isArray(card.interactions) && card.interactions.length > 0) {
      const bar = el("div", "oo-actions");
      for (const intent of card.interactions) {
        bar.appendChild(renderWorkItemAction(intent, body));
      }
      body.appendChild(bar);
    }
    if (bridge && bridge.canSendMessage && bridge.canSendMessage()) {
      const syncBar = el("div", "oo-actions");
      const isErr = Boolean(card.payload && (card.payload.error || card.payload.phase === "rejected"));
      const syncBtn = el("button", "oo-btn", isErr ? "\uD83D\uDCAC 将拦截原因同步到对话" : "\uD83D\uDCAC 同步当前状态到对话");
      syncBtn.type = "button";
      syncBtn.addEventListener("click", () => notifyChat(buildSyncMessage(card)));
      syncBar.appendChild(syncBtn);
      body.appendChild(syncBar);
    }
    wrap.append(body);
    if (!isPublicCard && state.showDebugJson) {
      const jsonPre = el("pre", "oo-json", JSON.stringify(card, null, 2));
      jsonPre.style.display = "none";
      let showingJson = false;
      btnJson.addEventListener("click", () => {
        showingJson = !showingJson;
        body.style.display = showingJson ? "none" : "";
        jsonPre.style.display = showingJson ? "" : "none";
        btnJson.textContent = showingJson ? "返回卡片" : "原始数据";
        if (showingJson)
          btnJson.classList.add("oo-btn-on");
        else
          btnJson.classList.remove("oo-btn-on");
      });
      wrap.append(jsonPre);
    }
    return wrap;
  }
  const counterChatCbs = createCounterChatCallbacks({ state, bridge, extractToolPayload, render: () => render() });
  const societyCbs = createSocietyCallbacks({
    state,
    bridge,
    extractToolPayload,
    applyToolResult: (rawRes) => applyToolResultImpl(rawRes),
    render: () => render()
  });
  societyCbs.onLocalRender = () => render();
  societyCbs.onOpenCounterChat = (opts) => counterChatCbs.openCounterChat(opts);
  function render() {
    clearNode(root);
    const shell = el("div", "oo-shell");
    const isPublicActive = Boolean(state.currentCard && state.currentCard.actor && state.currentCard.actor.role === "__public__");
    const { activeSid: activeSidForDash, entry: activeDashEntry } = syncDashboardCache(state, isPublicActive);
    if (state.sessions.length > 0 && state.currentCard && !isPublicActive && !state.hideSessionBar) {
      const swCbs = createSwitcherCallbacks({ state, bridge, extractToolPayload, invokeServerTool, render });
      const bindCbs = createBindingsCallbacks({ state, bridge, extractToolPayload, invokeServerTool, render });
      shell.appendChild(renderIdentitySwitcher(el, clearNode, state, {
        formatActorRole,
        ...swCbs,
        onToggleBindings: () => {
          state._bindingsOpen = !state._bindingsOpen;
          if (state._bindingsOpen) {
            state._societyOpen = false;
            state._sopDrawerOpen = false;
            bindCbs.loadBindings();
          } else
            bindCbs.closeBindings();
        },
        onToggleSociety: () => {
          const wasChat = counterChatCbs.ensureChat().open;
          counterChatCbs.ensureChat().open = false;
          state._societyOpen = wasChat ? true : !state._societyOpen;
          if (state._societyOpen) {
            state._bindingsOpen = false;
            state._sopDrawerOpen = false;
            counterChatCbs.ensureQueue().open = false;
            state.banner = null;
            societyCbs.loadSociety();
          } else
            render();
        },
        onToggleStaffQueue: () => counterChatCbs.toggleStaffQueue(),
        onCloseCounterChat: () => {
          counterChatCbs.closeCounterChat();
          if (state._societyOpen)
            societyCbs.loadSociety();
        },
        onToggleSop: () => {
          state._sopDrawerOpen = !state._sopDrawerOpen;
          render();
        },
        onRefreshActive: () => {
          if (!activeSidForDash)
            return;
          state._wbSubView = "home";
          invokeServerTool("get_role_handbook", { session_id: activeSidForDash }, "正在刷新工作台...", { replaceTop: true });
        }
      }));
      if (state._bindingsOpen) {
        shell.appendChild(renderBindingsPanel(el, state, {
          onRefresh: () => bindCbs.loadBindings(),
          onSuspend: (b) => bindCbs.mutateBinding("suspend_binding", b),
          onRevoke: (b) => bindCbs.mutateBinding("revoke_binding", b),
          onAccept: (b) => bindCbs.mutateBinding("accept_binding", b),
          onClose: bindCbs.closeBindings,
          onToggleBindAgentForm: bindCbs.toggleBindAgentForm,
          onBindExternalAgent: bindCbs.bindExternalAgent,
          onDismissIssuedLease: bindCbs.dismissIssuedLease,
          onSwitchToAdmin: bindCbs.switchToAdmin,
          onRender: render
        }));
      }
    }
    if (counterChatCbs.ensureQueue().open && state.currentCard && !isPublicActive) {
      shell.appendChild(renderStaffReceptionDrawer(el, state, counterChatCbs));
    }
    if (state._sopDrawerOpen && state.currentCard) {
      const memCbs = createMemoryCallbacks({ state, bridge, extractToolPayload, render });
      shell.appendChild(renderMemorySopDrawer(el, state, memCbs, {
        onClose: () => {
          state._sopDrawerOpen = false;
          render();
        },
        isPublic: isPublicActive
      }));
    }
    dirtyGuardHost = el("div", "oo-dirty-guard-host");
    shell.appendChild(dirtyGuardHost);
    refreshDirtyGuardBar();
    bannerHost = el("div", "oo-banner-host");
    shell.appendChild(bannerHost);
    refreshBannerBar();
    if (counterChatCbs.ensureChat().open) {
      shell.appendChild(renderCounterChatPanel(el, state, counterChatCbs));
    } else if (state._societyOpen && state.switcherMode !== "production") {
      shell.appendChild(renderSocietyPanel(el, state, societyCbs, state.currentCard ? { onClose: () => {
        state._societyOpen = false;
        render();
      } } : {}));
    } else if (state.currentCard) {
      shell.appendChild(mountSituationLayout(el, state, {
        activeSid: activeSidForDash,
        dashEntry: activeDashEntry,
        cardEl: renderCard(state.currentCard),
        invokeServerTool,
        render
      }));
    } else if (state.societyOverview && state.switcherMode !== "production") {
      shell.appendChild(renderSocietyPanel(el, state, societyCbs));
    } else if (state.rawFallback) {
      const wrap = el("div", "oo-card-wrap");
      const head = el("div", "oo-head");
      head.appendChild(el("span", "oo-badge oo-badge-service", "业务结果"));
      head.appendChild(el("span", "oo-title", "OpenOntology 业务工作台"));
      wrap.appendChild(head);
      wrap.appendChild(el("pre", "oo-json", JSON.stringify(state.rawFallback, null, 2)));
      shell.appendChild(wrap);
    } else if (!state.loadingText) {
      const empty = el("div", "oo-empty");
      empty.appendChild(el("div", "oo-empty-title", "业务运行态工作台"));
      empty.appendChild(el("div", "", "当前还没有打开的业务会话。请在对话中直接说出您要进入的业务和岗位（例如“用对应业务岗位身份打开系统工作台”），启动后这里会自动展示可交互的岗位、对象与服务卡片。"));
      const bar = el("div", "oo-actions");
      bar.style.justifyContent = "center";
      const refBtn = el("button", "oo-btn oo-btn-primary", "↻ 刷新活跃会话");
      refBtn.type = "button";
      refBtn.addEventListener("click", () => refreshSessions());
      bar.appendChild(refBtn);
      empty.appendChild(bar);
      shell.appendChild(empty);
    }
    root.appendChild(shell);
  }
  function applyToolResultImpl(toolResult) {
    const parsed = extractToolPayload(toolResult);
    state.loadingText = "";
    if (parsed.sessions)
      state.sessions = parsed.sessions;
    if (parsed.data && parsed.data.switcher_mode)
      state.switcherMode = parsed.data.switcher_mode;
    if (parsed.data && parsed.data.roster !== undefined)
      state.identityRoster = parsed.data.roster;
    if (parsed.data && parsed.data.society !== undefined)
      state.societyOverview = parsed.data.society;
    ingestRoleDashboardMeta(state, parsed);
    if (parsed.card) {
      const cardIsPublic = Boolean(parsed.card.actor && parsed.card.actor.role === "__public__");
      const cardIsMailbox = parsed.card.card_type === "mailbox";
      if (cardIsPublic || cardIsMailbox) {
        state.societyOverview = null;
      }
      state._societyOpen = false;
      state.rawFallback = null;
      if (parsed.card.session_id) {
        const matchedS = state.sessions.find((s) => s.session_id === parsed.card.session_id);
        if (matchedS)
          recordRecentIdentity(state, matchedS);
      }
      const applied = focusSync.handleRemoteCard(parsed.card, parsed.data && parsed.data.focus_seq, { fromAgent: true });
      if (parsed.data && Array.isArray(parsed.data.linked_identities)) {
        state.linkedIdentities = parsed.data.linked_identities;
      }
      if (!applied) {
        if (parsed.sessions && !state.isFormDirty)
          render();
        else
          refreshBannerBar();
      }
      return;
    }
    if (parsed.error) {
      state.banner = { text: `操作未通过：${parsed.error.message}`, isError: true };
      render();
      return;
    }
    if (parsed.sessions) {
      state.currentCard = null;
      state.activeSessionId = null;
      state.rawFallback = null;
      if (state.societyOverview && state.switcherMode !== "production") {
        state._societyOpen = true;
        state._bindingsOpen = false;
        state._sopDrawerOpen = false;
        counterChatCbs.ensureChat().open = false;
        counterChatCbs.ensureQueue().open = false;
        state.banner = null;
      }
      render();
      return;
    }
    if (parsed.data && Object.keys(parsed.data).length > 0) {
      state.rawFallback = parsed.data;
    }
    render();
  }
  return {
    state,
    render,
    pollFocus: () => focusSync.pollFocus(),
    startFocusPolling: (w, d, ms) => focusSync.startAutoPoll(w, d, ms),
    stopFocusPolling: () => focusSync.stopAutoPoll(),
    markFormDirty: (v) => {
      state.isFormDirty = Boolean(v);
    },
    setHostOptions: (opts) => {
      let changed = false;
      if (opts && typeof opts.hideSessionBar === "boolean") {
        state.hideSessionBar = opts.hideSessionBar;
        changed = true;
      }
      if (opts && typeof opts.showDebugTools === "boolean") {
        state.showDebugJson = opts.showDebugTools;
        changed = true;
      }
      if (changed)
        render();
    },
    setLoading(text) {
      state.loadingText = text || "";
      if (bannerHost && (state.isFormDirty || state.currentCard)) {
        refreshBannerBar();
      } else {
        render();
      }
    },
    applyToolResult: applyToolResultImpl
  };
}

// src/client.js
var VERSION = "0.2.0";
var name = "openontology-m0-cards";
var WORKBENCH_TAB_ID = "dsh-openontology-m0-workbench";
var WORKBENCH_TAB_KIND = "openontology-workbench";
var WRAP_CLASS = "dsh-oo-card-wrap";
var processed = new Map;
var styleEl = null;
var SHARED_CSS = ":root {\n  color-scheme: light dark;\n}\n\nbody.dark,\n.dark,\n[data-theme=\"dark\"] {\n  --color-background-primary: #161b22;\n  --color-background-secondary: #1f2630;\n  --color-text-secondary: #adbac7;\n  --color-text-danger: #ff7b72;\n  --color-border-danger: rgba(255, 123, 114, 0.55);\n  --color-background-danger: rgba(248, 81, 73, 0.18);\n  --color-text-warning: #e3b341;\n  --color-border-warning: rgba(227, 179, 65, 0.55);\n  --color-background-warning: rgba(210, 153, 34, 0.2);\n  --color-text-success: #56d364;\n}\n\n* {\n  box-sizing: border-box;\n}\n\nhtml, body {\n  margin: 0;\n  padding: 0;\n  width: 100%;\n  max-width: 100%;\n  overflow-x: hidden;\n  background: var(--color-background-primary, transparent);\n  color: var(--color-text-primary, #1f2328);\n  font-family: var(--font-sans, -apple-system, BlinkMacSystemFont, \"Segoe UI\", \"PingFang SC\", \"Hiragino Sans GB\", \"Microsoft YaHei\", sans-serif);\n  font-size: 13px;\n  line-height: 1.5;\n}\n\n#app {\n  padding: 2px;\n  width: 100%;\n  max-width: 100%;\n  min-width: 0;\n}\n\n.oo-shell {\n  display: flex;\n  flex-direction: column;\n  gap: 8px;\n  width: 100%;\n  max-width: 100%;\n  min-width: 0;\n  container-type: inline-size;\n}\n\n.oo-session-bar {\n  display: flex;\n  align-items: center;\n  gap: 6px;\n  flex-wrap: wrap;\n  padding: 8px 10px;\n  border: 1px solid var(--color-border-primary, rgba(128, 128, 128, 0.28));\n  border-radius: 10px;\n  background: var(--color-background-secondary, rgba(128, 128, 128, 0.05));\n  width: 100%;\n  max-width: 100%;\n  min-width: 0;\n}\n\n.oo-session-label {\n  font-size: 11px;\n  font-weight: 700;\n  color: var(--color-text-secondary, rgba(128, 128, 128, 0.85));\n  margin-right: 4px;\n}\n\n.oo-card-wrap {\n  border: 1px solid var(--color-border-primary, rgba(128, 128, 128, 0.3));\n  border-radius: 10px;\n  overflow: hidden;\n  background: var(--color-background-primary, rgba(128, 128, 128, 0.03));\n  width: 100%;\n  max-width: 100%;\n  min-width: 0;\n}\n\n.oo-card-wrap.oo-sandbox {\n  border-color: var(--color-border-warning, rgba(245, 158, 11, 0.65));\n}\n\n.oo-head {\n  display: flex;\n  align-items: center;\n  gap: 8px;\n  flex-wrap: wrap;\n  padding: 8px 12px;\n  border-bottom: 1px solid var(--color-border-secondary, rgba(128, 128, 128, 0.22));\n  background: var(--color-background-secondary, rgba(128, 128, 128, 0.06));\n}\n\n.oo-title {\n  font-weight: 700;\n  font-size: 13.5px;\n  margin-right: auto;\n  color: var(--color-text-primary, inherit);\n}\n\n.oo-badge {\n  display: inline-flex;\n  align-items: center;\n  gap: 3px;\n  padding: 1px 8px;\n  border-radius: 999px;\n  font-size: 11px;\n  font-weight: 600;\n  border: 1px solid var(--color-border-primary, rgba(128, 128, 128, 0.35));\n  color: var(--color-text-primary, inherit);\n}\n\n.oo-badge-role {\n  background: rgba(99, 102, 241, 0.14);\n  border-color: rgba(99, 102, 241, 0.45);\n}\n\n.oo-badge-entity {\n  background: var(--color-background-info, rgba(14, 165, 233, 0.14));\n  border-color: var(--color-border-info, rgba(14, 165, 233, 0.45));\n}\n\n.oo-badge-service {\n  background: var(--color-background-success, rgba(16, 185, 129, 0.14));\n  border-color: var(--color-border-success, rgba(16, 185, 129, 0.45));\n}\n\n.oo-badge-mailbox {\n  background: rgba(236, 72, 153, 0.14);\n  border-color: rgba(236, 72, 153, 0.45);\n}\n\n.oo-badge-sandbox {\n  background: var(--color-background-warning, rgba(245, 158, 11, 0.2));\n  border-color: var(--color-border-warning, rgba(245, 158, 11, 0.6));\n  color: var(--color-text-warning, #d97706);\n}\n\n.oo-badge-live {\n  background: var(--color-background-success, rgba(34, 197, 94, 0.15));\n  border-color: var(--color-border-success, rgba(34, 197, 94, 0.45));\n  color: var(--color-text-success, #16a34a);\n}\n\n.oo-badge-warn {\n  background: var(--color-background-warning, rgba(245, 158, 11, 0.16));\n  border-color: var(--color-border-warning, rgba(245, 158, 11, 0.55));\n  color: var(--color-text-warning, #d97706);\n}\n\n.oo-badge-err {\n  background: var(--color-background-danger, rgba(239, 68, 68, 0.15));\n  border-color: var(--color-border-danger, rgba(239, 68, 68, 0.55));\n  color: var(--color-text-danger, #dc2626);\n}\n\n.oo-badge-mask {\n  background: var(--color-background-tertiary, rgba(148, 163, 184, 0.16));\n  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;\n}\n\n.oo-subbar {\n  display: flex;\n  align-items: center;\n  gap: 8px;\n  flex-wrap: wrap;\n  padding: 5px 12px;\n  font-size: 11.5px;\n  color: var(--color-text-secondary, rgba(128, 128, 128, 0.85));\n  border-bottom: 1px solid var(--color-border-secondary, rgba(128, 128, 128, 0.16));\n}\n\n.oo-body {\n  padding: 12px;\n  min-width: 0;\n  max-width: 100%;\n  overflow-x: hidden;\n  overflow-y: auto;\n}\n\n.oo-sec-title {\n  font-size: 11px;\n  font-weight: 700;\n  text-transform: uppercase;\n  letter-spacing: 0.04em;\n  color: var(--color-text-secondary, rgba(128, 128, 128, 0.85));\n  margin: 12px 0 6px;\n}\n\n.oo-sec-title:first-child {\n  margin-top: 0;\n}\n\n.oo-grid {\n  display: grid;\n  grid-template-columns: repeat(auto-fill, minmax(min(190px, 100%), 1fr));\n  gap: 8px;\n  min-width: 0;\n}\n\n.oo-kv {\n  padding: 7px 9px;\n  border: 1px solid var(--color-border-secondary, rgba(128, 128, 128, 0.22));\n  border-radius: 7px;\n  background: var(--color-background-secondary, rgba(128, 128, 128, 0.03));\n}\n\n.oo-kv-badges {\n  display: flex;\n  flex-wrap: wrap;\n  gap: 6px;\n  align-items: center;\n}\n\n.oo-kv-k {\n  font-size: 11px;\n  color: var(--color-text-secondary, rgba(128, 128, 128, 0.82));\n  display: flex;\n  align-items: center;\n  gap: 4px;\n  flex-wrap: wrap;\n}\n\n.oo-kv-v {\n  font-size: 13px;\n  font-weight: 600;\n  word-break: break-word;\n  margin-top: 2px;\n}\n\n.oo-fsm {\n  display: flex;\n  align-items: center;\n  gap: 6px;\n  flex-wrap: wrap;\n  padding: 4px 0 6px;\n}\n\n.oo-fsm-st {\n  padding: 3px 10px;\n  border-radius: 999px;\n  font-size: 11.5px;\n  border: 1px solid var(--color-border-primary, rgba(128, 128, 128, 0.35));\n  opacity: 0.65;\n}\n\n.oo-fsm-cur {\n  background: var(--color-background-info, rgba(59, 130, 246, 0.2));\n  border-color: var(--color-border-info, rgba(59, 130, 246, 0.75));\n  color: var(--color-text-info, inherit);\n  font-weight: 700;\n  opacity: 1;\n}\n\n.oo-fsm-next {\n  background: var(--color-background-success, rgba(34, 197, 94, 0.15));\n  border-color: var(--color-border-success, rgba(34, 197, 94, 0.6));\n  opacity: 1;\n}\n\n.oo-table-wrap {\n  width: 100%;\n  max-width: 100%;\n  overflow-x: auto;\n  -webkit-overflow-scrolling: touch;\n  scrollbar-gutter: stable;\n  scrollbar-width: thin;\n  border: 1px solid var(--color-border-secondary, rgba(128, 128, 128, 0.22));\n  border-radius: 7px;\n}\n\n.oo-table-wrap::-webkit-scrollbar {\n  height: 7px;\n}\n\n.oo-table-wrap::-webkit-scrollbar-thumb {\n  background: var(--color-border-primary, rgba(128, 128, 128, 0.42));\n  border-radius: 4px;\n}\n\n.oo-table {\n  width: max-content;\n  min-width: 100%;\n  border-collapse: collapse;\n  font-size: 12px;\n}\n\n@media (min-width: 820px) {\n  .oo-table {\n    width: max-content;\n    min-width: 100%;\n  }\n}\n\n.oo-table th:last-child,\n.oo-table td:last-child {\n  padding-right: 16px;\n}\n\n.oo-table.oo-table-diff {\n  width: 100%;\n  table-layout: auto;\n}\n\n.oo-table th,\n.oo-table td {\n  text-align: left;\n  padding: 6px 9px;\n  border-bottom: 1px solid var(--color-border-secondary, rgba(128, 128, 128, 0.2));\n  vertical-align: top;\n}\n\n.oo-table th {\n  font-weight: 700;\n  color: var(--color-text-secondary, inherit);\n  background: var(--color-background-secondary, rgba(128, 128, 128, 0.06));\n  white-space: nowrap;\n}\n\n.oo-table td {\n  white-space: nowrap;\n  max-width: 360px;\n  overflow: hidden;\n  text-overflow: ellipsis;\n}\n\n.oo-table td.oo-cell-wrap {\n  white-space: normal;\n  word-break: break-word;\n  min-width: 140px;\n  max-width: 420px;\n  overflow: visible;\n  text-overflow: clip;\n}\n\n.oo-table td.oo-diff-cell {\n  white-space: normal;\n  word-break: break-word;\n  min-width: 220px;\n  max-width: none;\n  overflow: visible;\n  text-overflow: clip;\n}\n\n.oo-table tr:last-child td {\n  border-bottom: none;\n}\n\n.oo-table tbody tr.oo-row-clickable {\n  cursor: pointer;\n}\n\n.oo-table tbody tr.oo-row-clickable:hover {\n  background: var(--color-background-secondary, rgba(59, 130, 246, 0.06));\n}\n\n.oo-diff-del {\n  color: var(--color-text-danger, #dc2626);\n  text-decoration: line-through;\n}\n\n.oo-diff-arrow {\n  opacity: 0.65;\n  margin: 0 5px;\n  font-weight: 600;\n}\n\n.oo-diff-add {\n  color: var(--color-text-success, #16a34a);\n  font-weight: 700;\n}\n\n.oo-item {\n  padding: 8px 10px;\n  border: 1px solid var(--color-border-secondary, rgba(128, 128, 128, 0.24));\n  border-radius: 8px;\n  margin-bottom: 6px;\n  background: var(--color-background-secondary, rgba(128, 128, 128, 0.03));\n}\n\n.oo-item-err {\n  border-color: var(--color-border-danger, rgba(239, 68, 68, 0.55));\n  background: var(--color-background-danger, rgba(239, 68, 68, 0.08));\n}\n\n.oo-item-top {\n  display: flex;\n  align-items: center;\n  gap: 6px;\n  flex-wrap: wrap;\n  margin-bottom: 4px;\n}\n\n.oo-actions {\n  display: flex;\n  align-items: center;\n  gap: 6px;\n  flex-wrap: wrap;\n  margin-top: 8px;\n}\n\n.oo-btn {\n  border: 1px solid var(--color-border-primary, rgba(128, 128, 128, 0.4));\n  background: transparent;\n  color: inherit;\n  border-radius: 6px;\n  padding: 4px 10px;\n  font-size: 11.5px;\n  cursor: pointer;\n  font-family: inherit;\n  line-height: 1.45;\n  transition: background 120ms ease, border-color 120ms ease;\n}\n\n.oo-btn:hover:not(:disabled) {\n  border-color: var(--color-border-info, rgba(59, 130, 246, 0.65));\n  background: var(--color-background-secondary, rgba(128, 128, 128, 0.1));\n}\n\n.oo-btn:disabled {\n  opacity: 0.5;\n  cursor: not-allowed;\n}\n\n.oo-btn-primary {\n  background: var(--color-background-info, rgba(59, 130, 246, 0.2));\n  border-color: var(--color-border-info, rgba(59, 130, 246, 0.65));\n  font-weight: 600;\n}\n\n.oo-btn-danger {\n  background: var(--color-background-danger, rgba(220, 38, 38, 0.12));\n  border-color: var(--color-border-danger, rgba(185, 28, 28, 0.5));\n  color: var(--color-text-danger, #b91c1c);\n  font-weight: 600;\n}\n\n.oo-btn-on {\n  background: var(--color-background-info, rgba(37, 99, 235, 0.22));\n  border-color: var(--color-border-info, rgba(37, 99, 235, 0.85));\n  font-weight: 700;\n}\n\n.oo-form {\n  margin-top: 8px;\n  padding: 10px;\n  border: 1px solid var(--color-border-info, rgba(59, 130, 246, 0.4));\n  border-radius: 8px;\n  background: var(--color-background-secondary, rgba(59, 130, 246, 0.04));\n}\n\n.oo-form-head {\n  display: flex;\n  align-items: center;\n  gap: 6px;\n  flex-wrap: wrap;\n  margin-bottom: 8px;\n  font-weight: 600;\n  font-size: 12px;\n}\n\n.oo-form-grid {\n  display: grid;\n  grid-template-columns: repeat(auto-fit, minmax(min(300px, 100%), 1fr));\n  gap: 10px 12px;\n  align-items: end;\n}\n\n@media (min-width: 960px) {\n  .oo-form-grid {\n    grid-template-columns: repeat(auto-fit, minmax(340px, 1fr));\n  }\n}\n\n.oo-field {\n  display: flex;\n  flex-direction: column;\n  gap: 3px;\n  min-width: 0;\n}\n\n.oo-field label {\n  font-size: 11px;\n  font-weight: 600;\n  color: var(--color-text-secondary, inherit);\n  display: flex;\n  align-items: center;\n  gap: 4px;\n}\n\n.oo-req {\n  color: var(--color-text-danger, #dc2626);\n}\n\n.oo-checkbox {\n  width: 16px;\n  height: 16px;\n  align-self: flex-start;\n  margin-top: 6px;\n  accent-color: var(--color-accent, #0969da);\n  cursor: pointer;\n}\n\n.oo-input {\n  padding: 5px 8px;\n  border: 1px solid var(--color-border-primary, rgba(128, 128, 128, 0.45));\n  border-radius: 6px;\n  background: var(--color-background-primary, transparent);\n  color: inherit;\n  font-size: 12px;\n  font-family: inherit;\n  max-width: 100%;\n  box-sizing: border-box;\n}\n\n.oo-input[readonly] {\n  opacity: 0.72;\n  background: var(--color-background-tertiary, rgba(128, 128, 128, 0.12));\n  cursor: not-allowed;\n}\n\n.oo-input:focus {\n  outline: none;\n  border-color: var(--color-ring-info, rgba(59, 130, 246, 0.85));\n}\n\n.oo-form-err {\n  color: var(--color-text-danger, #dc2626);\n  font-size: 11.5px;\n  margin-top: 6px;\n}\n\n.oo-status-banner {\n  padding: 7px 10px;\n  border-radius: 7px;\n  font-size: 12px;\n  border: 1px solid var(--color-border-info, rgba(59, 130, 246, 0.4));\n  background: var(--color-background-info, rgba(59, 130, 246, 0.1));\n}\n\n.oo-status-banner.oo-status-err {\n  border-color: var(--color-border-danger, rgba(239, 68, 68, 0.55));\n  background: var(--color-background-danger, rgba(239, 68, 68, 0.1));\n  color: var(--color-text-danger, #dc2626);\n}\n\n.oo-empty {\n  padding: 18px 14px;\n  border: 1px dashed var(--color-border-primary, rgba(128, 128, 128, 0.35));\n  border-radius: 10px;\n  text-align: center;\n  color: var(--color-text-secondary, rgba(128, 128, 128, 0.85));\n}\n\n.oo-empty-title {\n  font-weight: 700;\n  font-size: 14px;\n  color: var(--color-text-primary, inherit);\n  margin-bottom: 6px;\n}\n\n.oo-json {\n  margin: 0;\n  padding: 10px;\n  font-size: 11px;\n  overflow: auto;\n  max-height: 55vh;\n  white-space: pre-wrap;\n  word-break: break-word;\n  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;\n}\n\n.oo-toolbar {\n  display: flex;\n  align-items: center;\n  gap: 6px;\n  flex-wrap: wrap;\n  margin-bottom: 8px;\n}\n\n.oo-search-input {\n  flex: 1 1 200px;\n  min-width: 160px;\n}\n\n.oo-facet-row {\n  display: flex;\n  align-items: center;\n  gap: 5px;\n  flex-wrap: wrap;\n  margin-bottom: 8px;\n}\n\n.oo-facet-label {\n  font-size: 11px;\n  font-weight: 600;\n  color: var(--color-text-secondary, rgba(128, 128, 128, 0.85));\n}\n\n.oo-th-sort {\n  cursor: pointer;\n  user-select: none;\n  white-space: nowrap;\n  padding-right: 12px;\n}\n\n.oo-th-sort:hover {\n  color: var(--color-text-info, #3b82f6);\n}\n\n.oo-tabs {\n  display: flex;\n  align-items: center;\n  gap: 6px;\n  flex-wrap: wrap;\n  margin-bottom: 8px;\n  min-width: 0;\n  max-width: 100%;\n}\n\n.oo-tab-panel {\n  margin-top: 2px;\n  min-width: 0;\n  max-width: 100%;\n  overflow-x: hidden;\n}\n\n.oo-confirm-bar {\n  position: sticky;\n  top: 0;\n  z-index: 4;\n  display: flex;\n  align-items: center;\n  justify-content: space-between;\n  gap: 8px;\n  flex-wrap: wrap;\n  padding: 8px 10px;\n  margin-bottom: 10px;\n  border-radius: 8px;\n  border: 1px solid var(--color-border-warning, rgba(245, 158, 11, 0.55));\n  background: var(--color-background-warning, rgba(245, 158, 11, 0.14));\n}\n\n.oo-confirm-bar.oo-confirm-ok {\n  border-color: var(--color-border-success, rgba(34, 197, 94, 0.55));\n  background: var(--color-background-success, rgba(34, 197, 94, 0.12));\n}\n\n.oo-confirm-hint {\n  font-size: 12px;\n  font-weight: 600;\n}\n\n.oo-actions-inline {\n  margin-top: 0;\n}\n\n.oo-adv-wrap {\n  margin-top: 8px;\n}\n\n.oo-adv-toggle {\n  font-size: 11px;\n  opacity: 0.88;\n}\n\n.oo-adv-grid {\n  margin-top: 8px;\n  padding-top: 8px;\n  border-top: 1px dashed var(--color-border-secondary, rgba(128, 128, 128, 0.25));\n}\n\n.oo-field-wide {\n  grid-column: 1 / -1;\n}\n\n.oo-line-editor {\n  display: flex;\n  flex-direction: column;\n  gap: 6px;\n}\n\n.oo-line-table td {\n  white-space: normal;\n  padding: 4px 6px;\n}\n\n.oo-line-input {\n  width: 100%;\n  min-width: 82px;\n}\n\n.oo-line-summary {\n  font-size: 12px;\n  font-weight: 600;\n  color: var(--color-text-info, #2563eb);\n  padding: 2px 4px;\n}\n\n.oo-actor-chip {\n  display: inline-flex;\n  align-items: center;\n  gap: 5px;\n  padding: 2px 9px;\n  border-radius: 999px;\n  font-size: 11.5px;\n  font-weight: 700;\n  background: rgba(99, 102, 241, 0.14);\n  border: 1px solid rgba(99, 102, 241, 0.45);\n  color: var(--color-text-primary, inherit);\n}\n\n.oo-breadcrumbs {\n  display: flex;\n  align-items: center;\n  gap: 4px;\n  flex-wrap: wrap;\n  padding: 5px 12px;\n  font-size: 11.5px;\n  color: var(--color-text-secondary, rgba(128, 128, 128, 0.85));\n  background: var(--color-background-primary, transparent);\n  border-bottom: 1px solid var(--color-border-secondary, rgba(128, 128, 128, 0.14));\n}\n\n.oo-crumb-btn {\n  border: none;\n  background: transparent;\n  padding: 1px 4px;\n  border-radius: 4px;\n  font-size: 11.5px;\n  color: var(--color-text-info, #0969da);\n  cursor: pointer;\n  font-family: inherit;\n}\n\n.oo-crumb-btn:hover {\n  text-decoration: underline;\n  background: var(--color-background-secondary, rgba(128, 128, 128, 0.08));\n}\n\n.oo-crumb-sep {\n  opacity: 0.5;\n}\n\n.oo-crumb-cur {\n  font-weight: 600;\n  color: var(--color-text-primary, inherit);\n}\n\n.oo-crumb-ellipsis {\n  padding: 0 3px;\n  color: var(--color-text-secondary, rgba(128, 128, 128, 0.8));\n  user-select: none;\n}\n\n.oo-sop-banner {\n  margin-bottom: 10px;\n  padding: 8px 10px;\n  border-radius: 8px;\n  border: 1px solid var(--color-border-info, rgba(14, 165, 233, 0.35));\n  background: var(--color-background-info, rgba(14, 165, 233, 0.07));\n}\n\n.oo-sop-head {\n  display: flex;\n  align-items: center;\n  gap: 8px;\n  flex-wrap: wrap;\n}\n\n.oo-sop-preview {\n  flex: 1;\n  min-width: 180px;\n  font-size: 12px;\n  color: var(--color-text-primary, inherit);\n}\n\n.oo-btn-warn-subtle {\n  border-color: var(--color-border-warning, rgba(245, 158, 11, 0.55));\n  color: var(--color-text-warning, #d97706);\n  background: var(--color-background-warning, rgba(245, 158, 11, 0.1));\n}\n\n.oo-sandbox-reset-confirm {\n  display: inline-flex;\n  align-items: center;\n  gap: 6px;\n  flex-wrap: wrap;\n  font-size: 11.5px;\n  color: var(--color-text-warning, #d97706);\n}\n\n.oo-tab {\n  border: 1px solid var(--color-border-primary, rgba(128, 128, 128, 0.35));\n  background: transparent;\n  color: var(--color-text-secondary, inherit);\n  border-radius: 7px;\n  padding: 5px 12px;\n  font-size: 12px;\n  font-weight: 500;\n  cursor: pointer;\n  font-family: inherit;\n  transition: all 120ms ease;\n}\n\n.oo-tab:hover {\n  background: var(--color-background-secondary, rgba(128, 128, 128, 0.08));\n  color: var(--color-text-primary, inherit);\n}\n\n.oo-tab-active {\n  background: var(--color-background-info, rgba(37, 99, 235, 0.16));\n  border-color: var(--color-border-info, rgba(37, 99, 235, 0.75));\n  color: var(--color-text-info, #0969da);\n  font-weight: 700;\n  box-shadow: inset 0 -2px 0 var(--color-border-info, #0969da);\n}\n\n.oo-pill {\n  display: inline-flex;\n  align-items: center;\n  padding: 1px 7px;\n  border-radius: 999px;\n  font-size: 11px;\n  font-weight: 600;\n  white-space: nowrap;\n}\n\n.oo-pill-danger {\n  background: var(--color-background-danger, rgba(239, 68, 68, 0.15));\n  color: var(--color-text-danger, #b91c1c);\n  border: 1px solid var(--color-border-danger, rgba(239, 68, 68, 0.45));\n}\n\n.oo-pill-warn {\n  background: var(--color-background-warning, rgba(245, 158, 11, 0.16));\n  color: var(--color-text-warning, #854d0e);\n  border: 1px solid var(--color-border-warning, rgba(245, 158, 11, 0.5));\n}\n\n.oo-pill-info {\n  background: var(--color-background-info, rgba(9, 105, 218, 0.12));\n  color: var(--color-text-info, #0969da);\n  border: 1px solid var(--color-border-info, rgba(9, 105, 218, 0.4));\n}\n\n.oo-pill-ok {\n  background: var(--color-background-success, rgba(26, 127, 55, 0.14));\n  color: var(--color-text-success, #1a7f37);\n  border: 1px solid var(--color-border-success, rgba(26, 127, 55, 0.45));\n}\n\n.oo-pill-muted {\n  background: var(--color-background-tertiary, rgba(148, 163, 184, 0.16));\n  color: var(--color-text-secondary, #59636e);\n  border: 1px solid var(--color-border-secondary, rgba(148, 163, 184, 0.35));\n}\n\n.oo-receipt-callout {\n  padding: 9px 11px;\n  border-radius: 8px;\n  margin-bottom: 10px;\n  border: 1px solid var(--color-border-success, rgba(26, 127, 55, 0.45));\n  background: var(--color-background-success, rgba(26, 127, 55, 0.08));\n}\n\n.oo-receipt-callout-err {\n  border-color: var(--color-border-danger, rgba(239, 68, 68, 0.45));\n  background: var(--color-background-danger, rgba(239, 68, 68, 0.08));\n}\n\n.oo-receipt-head {\n  display: flex;\n  align-items: center;\n  gap: 6px;\n  flex-wrap: wrap;\n  font-weight: 700;\n  font-size: 12px;\n  margin-bottom: 5px;\n}\n\n.oo-receipt-hint {\n  font-size: 11px;\n  color: var(--color-text-secondary, #59636e);\n  margin-top: 5px;\n}\n\n.oo-pending-bar {\n  display: flex;\n  align-items: center;\n  gap: 6px;\n  flex-wrap: wrap;\n  margin-bottom: 8px;\n}\n\n.oo-pending-pill {\n  border: 1px solid var(--color-border-warning, rgba(245, 158, 11, 0.55));\n  background: var(--color-background-warning, rgba(245, 158, 11, 0.12));\n  color: var(--color-text-warning, #854d0e);\n  border-radius: 999px;\n  padding: 3px 10px;\n  font-size: 11.5px;\n  font-weight: 700;\n  cursor: pointer;\n  font-family: inherit;\n}\n\n.oo-pending-pill:hover {\n  filter: brightness(0.95);\n}\n\n.oo-pending-pill-neutral {\n  border-color: var(--color-border-primary, rgba(128, 128, 128, 0.35));\n  background: var(--color-background-secondary, rgba(128, 128, 128, 0.08));\n  color: var(--color-text-secondary, inherit);\n  font-weight: 600;\n}\n\n.oo-status-banner.oo-status-ok {\n  display: flex;\n  align-items: center;\n  justify-content: space-between;\n  gap: 8px;\n  flex-wrap: wrap;\n  border-color: var(--color-border-success, rgba(26, 127, 55, 0.5));\n  background: var(--color-background-success, rgba(26, 127, 55, 0.12));\n  color: var(--color-text-success, #1a7f37);\n  font-weight: 600;\n}\n\n.oo-badge-ok {\n  background: var(--color-background-success, rgba(26, 127, 55, 0.14));\n  border-color: var(--color-border-success, rgba(26, 127, 55, 0.45));\n  color: var(--color-text-success, #1a7f37);\n}\n\n.oo-badge-danger {\n  background: var(--color-background-danger, rgba(239, 68, 68, 0.15));\n  border-color: var(--color-border-danger, rgba(239, 68, 68, 0.5));\n  color: var(--color-text-danger, #b91c1c);\n}\n\n.oo-collapse-wrap {\n  margin-top: 10px;\n}\n\n.oo-collapse-body {\n  margin-top: 6px;\n}\n\n.oo-btn {\n  white-space: normal;\n  text-align: left;\n}\n\nselect.oo-input {\n  padding-right: 30px;\n  text-overflow: ellipsis;\n  max-width: 100%;\n}\n\n.oo-bool-group {\n  display: inline-flex;\n  align-items: center;\n  gap: 6px;\n  flex-wrap: wrap;\n}\n\n.oo-bool-opt {\n  border: 1px solid var(--color-border-primary, rgba(128, 128, 128, 0.4));\n  background: transparent;\n  color: inherit;\n  border-radius: 6px;\n  padding: 4px 12px;\n  font-size: 12px;\n  cursor: pointer;\n  font-family: inherit;\n}\n\n.oo-bool-opt-yes {\n  background: var(--color-background-success, rgba(26, 127, 55, 0.16));\n  border-color: var(--color-border-success, rgba(26, 127, 55, 0.7));\n  color: var(--color-text-success, #1a7f37);\n  font-weight: 700;\n}\n\n.oo-bool-opt-no {\n  background: var(--color-background-danger, rgba(239, 68, 68, 0.14));\n  border-color: var(--color-border-danger, rgba(239, 68, 68, 0.65));\n  color: var(--color-text-danger, #b91c1c);\n  font-weight: 700;\n}\n\n.oo-outbox-card {\n  padding: 8px 10px;\n  border-radius: 8px;\n  border: 1px solid var(--color-border-warning, rgba(245, 158, 11, 0.55));\n  background: var(--color-background-warning, rgba(245, 158, 11, 0.08));\n  margin-bottom: 6px;\n}\n\n.oo-btn-subtle {\n  border-color: transparent;\n  color: var(--color-text-secondary, rgba(128, 128, 128, 0.85));\n  font-size: 11px;\n  padding: 2px 7px;\n}\n\n.oo-btn-subtle:hover:not(:disabled) {\n  border-color: var(--color-border-secondary, rgba(128, 128, 128, 0.3));\n}\n\n.oo-textarea {\n  width: 100%;\n  min-height: 62px;\n  resize: vertical;\n  line-height: 1.5;\n}\n\n.oo-switcher-wrap {\n  position: relative;\n  width: 100%;\n  max-width: 100%;\n}\n\n.oo-switcher-bar {\n  display: flex;\n  align-items: center;\n  gap: 6px 8px;\n  flex-wrap: wrap;\n  min-width: 0;\n}\n\n.oo-switcher-bar .oo-badge,\n.oo-switcher-bindings-btn {\n  flex: 0 0 auto;\n  white-space: nowrap;\n}\n\n.oo-switcher-current {\n  font-weight: 700;\n  font-size: 12.5px;\n  white-space: nowrap;\n  overflow: hidden;\n  text-overflow: ellipsis;\n  min-width: 110px;\n  flex: 1 1 140px;\n}\n\n.oo-switcher-trigger {\n  margin-left: auto;\n  flex: 0 0 auto;\n  font-size: 11.5px;\n  padding: 3px 9px;\n}\n\n.oo-switcher-popover {\n  margin-top: 6px;\n  border: 1px solid var(--color-border-primary, rgba(128, 128, 128, 0.35));\n  border-radius: 10px;\n  background: var(--color-background-primary, var(--dsw-alias-bg-base, #ffffff));\n  box-shadow: 0 8px 24px rgba(15, 23, 42, 0.14);\n  padding: 8px;\n  display: flex;\n  flex-direction: column;\n  gap: 8px;\n  width: 100%;\n  max-width: 100%;\n  box-sizing: border-box;\n}\n\n.oo-switcher-top {\n  display: flex;\n  flex-direction: column;\n  gap: 6px;\n}\n\n.oo-switcher-search {\n  width: 100%;\n}\n\n.oo-switcher-scope {\n  display: flex;\n  align-items: center;\n  gap: 6px;\n  flex-wrap: wrap;\n}\n\n.oo-switcher-select {\n  flex: 1 1 130px;\n  min-width: 0;\n  font-size: 11.5px;\n  padding: 4px 26px 4px 8px;\n}\n\n.oo-switcher-body {\n  display: flex;\n  flex-direction: column;\n  gap: 6px;\n  max-height: 440px;\n  overflow-y: auto;\n  padding-bottom: 14px;\n}\n\n.oo-switcher-sec {\n  display: flex;\n  flex-direction: column;\n  gap: 3px;\n}\n\n.oo-switcher-sec-title {\n  font-size: 11px;\n  font-weight: 700;\n  color: var(--color-text-secondary, #59636e);\n  padding: 2px 4px;\n}\n\n.oo-switcher-group {\n  display: flex;\n  flex-direction: column;\n  gap: 2px;\n}\n\n.oo-switcher-group-head {\n  width: 100%;\n  text-align: left;\n  border: none;\n  background: var(--color-background-secondary, rgba(128, 128, 128, 0.08));\n  color: inherit;\n  border-radius: 6px;\n  padding: 5px 8px;\n  font-size: 12px;\n  font-weight: 600;\n  cursor: pointer;\n  font-family: inherit;\n}\n\n.oo-switcher-group-head:hover {\n  filter: brightness(0.96);\n}\n\n.oo-switcher-group-list {\n  display: flex;\n  flex-direction: column;\n  gap: 2px;\n  padding-left: 8px;\n  max-height: 220px;\n  overflow-y: auto;\n}\n\n.oo-switcher-row {\n  width: 100%;\n  display: flex;\n  align-items: center;\n  justify-content: space-between;\n  gap: 8px;\n  border: 1px solid transparent;\n  background: transparent;\n  color: inherit;\n  border-radius: 6px;\n  padding: 5px 8px;\n  font-size: 12px;\n  cursor: pointer;\n  font-family: inherit;\n  text-align: left;\n}\n\n.oo-switcher-row:hover {\n  background: var(--color-background-secondary, rgba(128, 128, 128, 0.1));\n}\n\n.oo-switcher-row-active {\n  background: var(--color-background-info, rgba(9, 105, 218, 0.1));\n  border-color: var(--color-border-info, rgba(9, 105, 218, 0.45));\n  font-weight: 700;\n}\n\n.oo-switcher-row-main {\n  min-width: 0;\n  overflow: hidden;\n  text-overflow: ellipsis;\n  white-space: nowrap;\n}\n\n.oo-switcher-row-meta {\n  display: inline-flex;\n  align-items: center;\n  gap: 5px;\n  flex: 0 0 auto;\n}\n\n.oo-switcher-cur-dot {\n  font-size: 11px;\n  color: var(--color-text-info, #0969da);\n  font-weight: 700;\n}\n\n.oo-switcher-lazy {\n  font-size: 11px;\n  color: var(--color-text-secondary, #57606a);\n  opacity: 0.85;\n}\n\n.oo-switcher-notice {\n  padding: 6px 8px;\n  border-radius: 6px;\n  background: var(--color-background-warning, rgba(210, 153, 34, 0.14));\n  color: var(--color-text-warning, #854d0e);\n  font-size: 11.5px;\n  line-height: 1.45;\n}\n\n.oo-badge-federated {\n  background: rgba(56, 189, 248, 0.14);\n  border-color: rgba(56, 189, 248, 0.45);\n  color: var(--color-text-info, #0969da);\n}\n\n.oo-switcher-linked {\n  padding: 6px;\n  border-radius: 8px;\n  background: var(--color-background-info, rgba(9, 105, 218, 0.06));\n  border: 1px dashed var(--color-border-info, rgba(9, 105, 218, 0.35));\n}\n\n.oo-bindings-drawer {\n  margin: 0 0 10px;\n  padding: 12px 14px;\n  border-radius: 10px;\n  border: 1px solid var(--color-border-primary, rgba(128, 128, 128, 0.3));\n  background: var(--color-background-secondary, rgba(128, 128, 128, 0.05));\n}\n\n.oo-bindings-head {\n  display: flex;\n  align-items: center;\n  justify-content: space-between;\n  gap: 10px;\n  flex-wrap: wrap;\n  margin-bottom: 10px;\n}\n\n.oo-bindings-title-wrap {\n  display: flex;\n  flex-direction: column;\n  gap: 2px;\n}\n\n.oo-bindings-grid {\n  display: flex;\n  flex-direction: column;\n  gap: 10px;\n}\n\n.oo-bindings-sec {\n  display: flex;\n  flex-direction: column;\n  gap: 6px;\n}\n\n.oo-binding-row {\n  display: flex;\n  align-items: center;\n  justify-content: space-between;\n  gap: 10px;\n  flex-wrap: wrap;\n  padding: 8px 10px;\n  border-radius: 8px;\n  border: 1px solid var(--color-border-secondary, rgba(128, 128, 128, 0.22));\n  background: var(--color-background-primary, transparent);\n}\n\n.oo-binding-info {\n  display: flex;\n  flex-direction: column;\n  gap: 3px;\n  min-width: 0;\n}\n\n.oo-binding-top {\n  display: flex;\n  align-items: center;\n  gap: 6px;\n  flex-wrap: wrap;\n}\n\n.oo-issued-lease-card {\n  margin: 0 0 12px;\n  padding: 12px 14px;\n  border-radius: 9px;\n  border: 1px solid var(--oo-ok-border, rgba(34, 197, 94, 0.45));\n  background: var(--oo-ok-bg, rgba(34, 197, 94, 0.08));\n  display: flex;\n  flex-direction: column;\n  gap: 8px;\n}\n\n.oo-issued-lease-head {\n  display: flex;\n  align-items: center;\n  justify-content: space-between;\n  gap: 8px;\n  flex-wrap: wrap;\n}\n\n.oo-lease-token-row {\n  display: flex;\n  align-items: center;\n  gap: 8px;\n  flex-wrap: wrap;\n}\n\n.oo-lease-token,\n.oo-lease-url {\n  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;\n  font-size: 12px;\n  padding: 4px 8px;\n  border-radius: 6px;\n  border: 1px solid var(--color-border-secondary, rgba(128, 128, 128, 0.3));\n  background: var(--color-background-primary, rgba(0, 0, 0, 0.06));\n  word-break: break-all;\n}\n\n.oo-issued-lease-meta,\n.oo-issued-lease-endpoints {\n  display: flex;\n  flex-direction: column;\n  gap: 4px;\n  word-break: break-word;\n}\n\n.oo-bind-agent-form {\n  margin: 0 0 12px;\n  padding: 12px 14px;\n  border-radius: 9px;\n  border: 1px solid var(--color-border-primary, rgba(128, 128, 128, 0.32));\n  background: var(--color-background-primary, transparent);\n  display: flex;\n  flex-direction: column;\n  gap: 10px;\n}\n\n.oo-bind-agent-form-head {\n  display: flex;\n  flex-direction: column;\n  gap: 3px;\n}\n\n.oo-bind-agent-grid {\n  display: grid;\n  grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));\n  gap: 10px;\n}\n\n.oo-bind-field {\n  display: flex;\n  flex-direction: column;\n  gap: 4px;\n  min-width: 0;\n}\n\n.oo-bind-label {\n  font-size: 12px;\n  font-weight: 600;\n}\n\n.oo-binding-name {\n  font-weight: 700;\n  font-size: 13px;\n  overflow-wrap: anywhere;\n  word-break: break-word;\n}\n\n.oo-switcher-society-btn {\n  white-space: nowrap;\n  flex: 0 0 auto;\n}\n\n.oo-empty .oo-btn-primary {\n  color: var(--color-text-primary, #1f2328);\n}\n\n.oo-pill-err {\n  background: var(--color-background-danger, rgba(239, 68, 68, 0.15));\n  color: var(--color-text-danger, #b91c1c);\n  border: 1px solid var(--color-border-danger, rgba(239, 68, 68, 0.45));\n}\n\n.oo-soc-wrap {\n  width: 100%;\n  max-width: 100%;\n  min-width: 0;\n}\n\n.oo-soc-stats {\n  gap: 6px;\n}\n\n.oo-soc-macro-strip {\n  padding: 10px 12px;\n  border-bottom: 1px solid var(--color-border-secondary, rgba(128, 128, 128, 0.2));\n  background: var(--color-background-primary, transparent);\n}\n\n.oo-soc-kpi-card.oo-soc-kpi-alert {\n  border-color: var(--color-border-warning, rgba(154, 103, 0, 0.55));\n  background: var(--color-background-warning, rgba(154, 103, 0, 0.1));\n}\n\n.oo-soc-kpi-val-alert {\n  color: var(--color-text-warning, #854d0e);\n}\n\n.oo-soc-clearing-sec,\n.oo-soc-negotiation-sec {\n  display: flex;\n  flex-direction: column;\n  gap: 6px;\n  margin-top: 6px;\n}\n\n.oo-soc-neg-title-line {\n  display: flex;\n  align-items: center;\n  gap: 6px;\n  flex-wrap: wrap;\n}\n\n.oo-thread-id-tag {\n  display: inline-block;\n  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;\n  font-size: 11px;\n  line-height: 1.35;\n  padding: 1px 6px;\n  border-radius: 5px;\n  border: 1px solid var(--color-border-secondary, rgba(128, 128, 128, 0.28));\n  background: var(--color-background-tertiary, rgba(128, 128, 128, 0.08));\n  color: var(--color-text-secondary, var(--dsw-alias-label-secondary, #57606a));\n  white-space: nowrap;\n}\n\n.oo-soc-neg-preview {\n  margin-top: 3px;\n  font-size: 11.5px;\n  word-break: break-word;\n}\n\n.oo-soc-flow-list {\n  display: flex;\n  flex-direction: column;\n  gap: 6px;\n}\n\n.oo-soc-flow-row {\n  display: flex;\n  align-items: center;\n  justify-content: space-between;\n  gap: 8px;\n  flex-wrap: wrap;\n  padding: 8px 10px;\n  border-radius: 8px;\n  border: 1px solid var(--color-border-secondary, rgba(128, 128, 128, 0.22));\n  background: var(--color-background-secondary, rgba(128, 128, 128, 0.03));\n}\n\n.oo-soc-flow-main {\n  min-width: 0;\n  flex: 1 1 220px;\n  display: flex;\n  flex-direction: column;\n  gap: 2px;\n}\n\n.oo-soc-flow-route-line {\n  display: flex;\n  align-items: center;\n  gap: 6px;\n  flex-wrap: wrap;\n}\n\n.oo-soc-flow-kind {\n  flex: 0 0 auto;\n  white-space: nowrap;\n}\n\n.oo-soc-flow-event {\n  font-size: 11.5px;\n  word-break: break-word;\n}\n\n.oo-soc-flow-route {\n  font-weight: 600;\n  font-size: 12.5px;\n  word-break: break-word;\n}\n\n.oo-soc-flow-meta {\n  display: flex;\n  align-items: center;\n  gap: 8px;\n  flex-wrap: wrap;\n}\n\n.oo-soc-flow-amt {\n  font-weight: 700;\n  font-variant-numeric: tabular-nums;\n  font-size: 13px;\n}\n\n.oo-soc-flow-nonmonetary {\n  font-size: 11.5px;\n  font-weight: 600;\n  color: var(--color-text-secondary, var(--dsw-alias-label-secondary, #57606a));\n  white-space: nowrap;\n}\n\n.oo-soc-flow-time {\n  font-size: 11px;\n  color: var(--color-text-secondary, var(--dsw-alias-label-secondary, #57606a));\n  font-variant-numeric: tabular-nums;\n}\n\n.oo-soc-tabs {\n  display: flex;\n  flex-wrap: wrap;\n  gap: 6px;\n  padding: 8px 12px;\n  border-bottom: 1px solid var(--color-border-secondary, rgba(128, 128, 128, 0.2));\n  background: var(--color-background-secondary, rgba(128, 128, 128, 0.04));\n}\n\n.oo-soc-grid {\n  display: grid;\n  grid-template-columns: repeat(auto-fill, minmax(min(240px, 100%), 1fr));\n  gap: 8px;\n  min-width: 0;\n}\n\n.oo-soc-item {\n  display: flex;\n  flex-direction: column;\n  gap: 6px;\n  padding: 10px 12px;\n  border-radius: 9px;\n  border: 1px solid var(--color-border-secondary, rgba(128, 128, 128, 0.25));\n  background: var(--color-background-secondary, rgba(128, 128, 128, 0.03));\n  min-width: 0;\n}\n\n.oo-soc-item > .oo-actions {\n  margin-top: auto;\n  padding-top: 2px;\n}\n\n.oo-soc-roles-details {\n  border-radius: 6px;\n}\n\n.oo-soc-roles-summary {\n  cursor: pointer;\n  list-style: none;\n  user-select: none;\n  color: var(--color-text-secondary, var(--dsw-alias-label-secondary, #57606a));\n}\n\n.oo-soc-roles-summary::-webkit-details-marker {\n  display: none;\n}\n\n.oo-soc-roles-summary::before {\n  content: \"▸ \";\n  display: inline-block;\n  font-size: 11px;\n}\n\n.oo-soc-roles-details[open] > .oo-soc-roles-summary::before {\n  content: \"▾ \";\n}\n\n.oo-soc-roles-all {\n  display: flex;\n  flex-wrap: wrap;\n  gap: 4px;\n  margin-top: 6px;\n  padding: 6px;\n  max-height: 120px;\n  overflow-y: auto;\n  border-radius: 6px;\n  border: 1px solid var(--color-border-secondary, rgba(128, 128, 128, 0.22));\n  background: var(--color-background-primary, transparent);\n}\n\n.oo-soc-role-chip {\n  font-size: 11px;\n  padding: 1px 6px;\n}\n\n.oo-soc-item-top {\n  display: flex;\n  align-items: center;\n  gap: 6px;\n  flex-wrap: wrap;\n}\n\n.oo-soc-item-name {\n  font-weight: 700;\n  font-size: 13px;\n  word-break: break-word;\n}\n\n.oo-soc-warn {\n  font-size: 11.5px;\n  padding: 4px 8px;\n  border-radius: 6px;\n  background: var(--color-background-warning, rgba(210, 153, 34, 0.14));\n  color: var(--color-text-warning, #854d0e);\n}\n\n.oo-btn-danger-subtle {\n  margin-left: auto;\n  color: var(--color-text-secondary, #57606a);\n}\n\n.oo-btn-danger-subtle:hover:not(:disabled) {\n  color: var(--color-text-danger, #b91c1c);\n  border-color: var(--color-border-danger, rgba(185, 28, 28, 0.45));\n  background: var(--color-background-danger, rgba(220, 38, 38, 0.08));\n}\n\n.oo-soc-delete-confirm {\n  margin-top: 4px;\n  padding: 8px 10px;\n  border-radius: 7px;\n  border: 1px solid var(--color-border-danger, rgba(185, 28, 28, 0.45));\n  background: var(--color-background-danger, rgba(220, 38, 38, 0.08));\n  display: flex;\n  flex-direction: column;\n  gap: 6px;\n}\n\n.oo-soc-delete-msg {\n  font-size: 11.5px;\n  line-height: 1.45;\n  color: var(--color-text-danger, #b91c1c);\n  font-weight: 600;\n}\n\n.oo-soc-filter {\n  display: flex;\n  gap: 6px;\n  flex-wrap: wrap;\n  margin-bottom: 8px;\n}\n\n.oo-soc-filter .oo-input {\n  flex: 1 1 180px;\n  min-width: 0;\n}\n\n.oo-soc-reg-list {\n  display: flex;\n  flex-direction: column;\n  gap: 6px;\n  max-height: 360px;\n  overflow-y: auto;\n  padding-right: 2px;\n}\n\n.oo-soc-reg-row {\n  display: flex;\n  align-items: flex-start;\n  gap: 8px;\n  padding: 8px 10px;\n  border-radius: 8px;\n  border: 1px solid var(--color-border-secondary, rgba(128, 128, 128, 0.25));\n  background: var(--color-background-primary, transparent);\n  cursor: pointer;\n}\n\n.oo-soc-reg-row-sel {\n  border-color: var(--color-border-info, #0969da);\n  background: var(--color-background-info, rgba(9, 105, 218, 0.08));\n}\n\n.oo-soc-checkbox {\n  margin-top: 3px;\n  flex: 0 0 auto;\n}\n\n.oo-soc-reg-info {\n  display: flex;\n  flex-direction: column;\n  gap: 4px;\n  min-width: 0;\n  flex: 1 1 auto;\n}\n\n.oo-soc-sel-bar {\n  margin-bottom: 8px;\n  font-weight: 600;\n  display: flex;\n  flex-direction: column;\n  gap: 6px;\n}\n\n.oo-soc-sel-chips {\n  display: flex;\n  flex-wrap: wrap;\n  gap: 6px;\n}\n\n.oo-soc-sel-chip {\n  display: inline-flex;\n  align-items: center;\n  gap: 4px;\n  font-size: 11.5px;\n  padding: 2px 8px;\n}\n\n.oo-soc-sel-chip-rm {\n  border: 0;\n  background: transparent;\n  color: inherit;\n  font: inherit;\n  font-size: 12px;\n  line-height: 1;\n  padding: 0 2px;\n  cursor: pointer;\n  opacity: 0.85;\n}\n\n.oo-soc-sel-chip-rm:hover {\n  opacity: 1;\n}\n\n.oo-soc-form-grid {\n  display: flex;\n  flex-wrap: wrap;\n  gap: 10px;\n  margin-bottom: 10px;\n}\n\n.oo-soc-field {\n  display: flex;\n  flex-direction: column;\n  gap: 4px;\n  min-width: 0;\n  flex: 1 1 min(230px, 100%);\n}\n\n.oo-soc-field-wide {\n  flex: 1.65 1 min(320px, 100%);\n}\n\n.oo-soc-field-cat {\n  flex: 0.85 1 min(170px, 100%);\n}\n\n.oo-switcher-queue-btn {\n  white-space: nowrap;\n  flex: 0 0 auto;\n}\n\n.oo-mem-tabs {\n  display: flex;\n  flex-wrap: wrap;\n  gap: 6px;\n  padding: 8px 12px 0;\n}\n\n.oo-mem-toolbar {\n  display: flex;\n  flex-wrap: wrap;\n  gap: 6px;\n  margin-bottom: 8px;\n}\n\n.oo-mem-search {\n  flex: 1 1 200px;\n  min-width: 0;\n}\n\n.oo-mem-badges {\n  display: flex;\n  flex-wrap: wrap;\n  gap: 4px;\n}\n\n.oo-mem-form {\n  display: flex;\n  flex-direction: column;\n  gap: 6px;\n}\n\n.oo-mem-textarea {\n  resize: vertical;\n  font-family: inherit;\n}\n\n.oo-mem-md {\n  margin: 6px 0;\n  padding: 8px 10px;\n  border-radius: 6px;\n  border: 1px solid var(--color-border-secondary, rgba(128, 128, 128, 0.25));\n  background: var(--color-background-secondary, rgba(128, 128, 128, 0.06));\n  white-space: pre-wrap;\n  word-break: break-word;\n  font-size: 12px;\n  line-height: 1.5;\n  max-height: 300px;\n  overflow-y: auto;\n}\n\n.oo-mem-caution {\n  border-left: 3px solid var(--color-danger, #cf222e);\n}\n\n.oo-mem-err {\n  color: var(--color-danger, #cf222e);\n  margin-bottom: 6px;\n}\n\n.oo-chat-wrap,\n.oo-staff-queue-wrap {\n  width: 100%;\n  max-width: 100%;\n  min-width: 0;\n}\n\n.oo-chat-context-bar {\n  gap: 6px;\n  flex-wrap: wrap;\n}\n\n.oo-chat-log {\n  display: flex;\n  flex-direction: column;\n  gap: 8px;\n  max-height: 360px;\n  overflow-y: auto;\n  scrollbar-gutter: stable;\n  padding: 10px 14px 10px 10px;\n  border-radius: 8px;\n  border: 1px solid var(--color-border-secondary, rgba(128, 128, 128, 0.22));\n  background: var(--color-background-secondary, rgba(128, 128, 128, 0.03));\n  margin-bottom: 10px;\n}\n\n.oo-chat-empty {\n  font-size: 12.5px;\n  color: var(--color-text-secondary, var(--dsw-alias-label-secondary, #57606a));\n  text-align: center;\n  padding: 16px 8px;\n}\n\n.oo-chat-msg {\n  display: flex;\n  flex-direction: column;\n  gap: 3px;\n  max-width: 88%;\n}\n\n.oo-chat-self {\n  align-self: flex-end;\n  align-items: flex-end;\n}\n\n.oo-chat-other {\n  align-self: flex-start;\n  align-items: flex-start;\n}\n\n.oo-chat-system {\n  align-self: center;\n  align-items: center;\n  max-width: 96%;\n}\n\n.oo-chat-meta {\n  font-size: 11px;\n  color: var(--color-text-secondary, var(--dsw-alias-label-secondary, #57606a));\n}\n\n.oo-chat-bubble {\n  padding: 8px 11px;\n  border-radius: 10px;\n  font-size: 13px;\n  line-height: 1.5;\n  white-space: pre-wrap;\n  word-break: break-word;\n  color: var(--color-text-primary, var(--dsw-alias-label-primary, inherit));\n  border: 1px solid var(--color-border-secondary, rgba(128, 128, 128, 0.28));\n  background: var(--color-background-primary, var(--dsw-alias-bg-base, rgba(128, 128, 128, 0.08)));\n}\n\n.oo-chat-self .oo-chat-bubble {\n  background: var(--color-background-info, rgba(9, 105, 218, 0.14));\n  border-color: var(--color-border-info, rgba(9, 105, 218, 0.4));\n}\n\n.oo-chat-system .oo-chat-bubble {\n  font-size: 12px;\n  background: var(--color-background-warning, rgba(210, 153, 34, 0.12));\n  border-color: var(--color-border-warning, rgba(210, 153, 34, 0.35));\n}\n\n.oo-chat-receipt {\n  margin-top: 4px;\n  padding: 6px 9px;\n  border-radius: 7px;\n  border: 1px solid var(--color-border-success, rgba(26, 127, 55, 0.35));\n  background: var(--color-background-success, rgba(26, 127, 55, 0.08));\n  font-size: 12px;\n}\n\n.oo-chat-receipt-title {\n  font-weight: 600;\n  margin-bottom: 2px;\n}\n\n.oo-chat-compose {\n  display: flex;\n  gap: 6px;\n  align-items: center;\n  min-width: 0;\n}\n\n.oo-chat-input {\n  flex: 1 1 auto;\n  min-width: 0;\n}\n\n.oo-chat-portal-bar {\n  margin-bottom: 10px;\n}\n\n.oo-staff-modes {\n  display: flex;\n  flex-direction: column;\n  gap: 6px;\n  margin-bottom: 10px;\n}\n\n.oo-staff-mode-item {\n  display: flex;\n  flex-wrap: wrap;\n  align-items: center;\n  gap: 8px;\n  padding: 8px 10px;\n  border-radius: 8px;\n  border: 1px solid var(--color-border-secondary, rgba(128, 128, 128, 0.22));\n  background: var(--color-background-secondary, rgba(128, 128, 128, 0.04));\n}\n\n.oo-staff-thread-list {\n  display: flex;\n  flex-direction: column;\n  gap: 10px;\n}\n\n.oo-staff-thread-card .oo-chat-log {\n  max-height: 220px;\n}\n\n.oo-chat-line {\n  line-height: 1.55;\n}\n\n.oo-chat-gap {\n  height: 6px;\n}\n\n.oo-chat-code {\n  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;\n  font-size: 11.5px;\n  padding: 1px 5px;\n  border-radius: 4px;\n  background: var(--color-background-secondary, rgba(128, 128, 128, 0.14));\n}\n\n.oo-chat-table-wrap {\n  margin: 6px 0;\n  max-width: 100%;\n}\n\n.oo-chat-table th,\n.oo-chat-table td {\n  padding: 5px 8px;\n  font-size: 12px;\n}\n\n.oo-chat-topbar {\n  gap: 8px;\n}\n\n/* =========================================================================\n   Situation-First Workbench (Left Entity.kind Nav + KPI Strip + Action-in-Row)\n   ========================================================================= */\n.oo-switcher-sop-btn,\n.oo-switcher-refresh-btn {\n  white-space: nowrap;\n  flex: 0 0 auto;\n}\n\n.oo-sop-drawer {\n  margin-bottom: 4px;\n}\n\n.oo-wb-layout {\n  display: grid;\n  grid-template-columns: 188px minmax(0, 1fr);\n  gap: 10px;\n  align-items: start;\n  width: 100%;\n  min-width: 0;\n}\n\n.oo-wb-sidebar {\n  display: flex;\n  flex-direction: column;\n  gap: 8px;\n  padding: 8px;\n  border-radius: 10px;\n  border: 1px solid var(--color-border-secondary, rgba(128, 128, 128, 0.24));\n  background: var(--color-background-secondary, rgba(128, 128, 128, 0.04));\n  min-width: 0;\n}\n\n.oo-wb-nav-group {\n  display: flex;\n  flex-direction: column;\n  gap: 3px;\n}\n\n.oo-wb-nav-group-title {\n  font-size: 11px;\n  font-weight: 700;\n  color: var(--color-text-secondary, var(--dsw-alias-label-secondary, #57606a));\n  padding: 4px 6px 2px;\n  letter-spacing: 0.02em;\n}\n\n.oo-wb-nav-item {\n  display: flex;\n  align-items: center;\n  justify-content: space-between;\n  gap: 6px;\n  width: 100%;\n  padding: 6px 8px;\n  border-radius: 7px;\n  border: 1px solid transparent;\n  background: transparent;\n  color: var(--color-text-primary, var(--dsw-alias-label-primary, inherit));\n  font-size: 12px;\n  text-align: left;\n  cursor: pointer;\n  font-family: inherit;\n  transition: background 120ms ease, border-color 120ms ease;\n}\n\n.oo-wb-nav-item:hover {\n  background: var(--color-background-primary, rgba(128, 128, 128, 0.1));\n}\n\n.oo-wb-nav-active {\n  background: var(--color-background-info, rgba(9, 105, 218, 0.14));\n  border-color: var(--color-border-info, rgba(9, 105, 218, 0.42));\n  font-weight: 600;\n}\n\n.oo-wb-nav-label {\n  overflow: hidden;\n  text-overflow: ellipsis;\n  white-space: nowrap;\n  min-width: 0;\n}\n\n.oo-wb-nav-badge {\n  flex: 0 0 auto;\n  font-size: 11px;\n  font-weight: 600;\n  padding: 1px 6px;\n  border-radius: 999px;\n  background: var(--color-background-secondary, rgba(128, 128, 128, 0.16));\n  color: var(--color-text-secondary, var(--dsw-alias-label-secondary, #57606a));\n}\n\n.oo-wb-nav-badge-warn {\n  background: var(--color-background-warning, rgba(217, 119, 6, 0.16));\n  color: var(--color-text-warning, #854d0e);\n}\n\n.oo-wb-main {\n  min-width: 0;\n  width: 100%;\n  max-width: 100%;\n  overflow-x: hidden;\n}\n\n.oo-wb-home {\n  display: flex;\n  flex-direction: column;\n  gap: 12px;\n  min-width: 0;\n}\n\n.oo-wb-mini-head {\n  display: flex;\n  align-items: center;\n  justify-content: space-between;\n  gap: 8px;\n  flex-wrap: wrap;\n  padding-bottom: 6px;\n  border-bottom: 1px solid var(--color-border-secondary, rgba(128, 128, 128, 0.2));\n}\n\n.oo-wb-onboarding {\n  padding: 14px 16px;\n  border-radius: 10px;\n  border: 1px solid var(--color-border-info, rgba(9, 105, 218, 0.4));\n  background: var(--color-background-info, rgba(9, 105, 218, 0.08));\n  display: flex;\n  flex-direction: column;\n  gap: 8px;\n}\n\n.oo-wb-onboarding-title {\n  font-size: 14px;\n  font-weight: 700;\n}\n\n.oo-wb-onboarding-sub {\n  font-size: 12.5px;\n  color: var(--color-text-secondary, var(--dsw-alias-label-secondary, #57606a));\n  line-height: 1.5;\n}\n\n.oo-wb-kpi-strip {\n  display: grid;\n  grid-template-columns: repeat(auto-fit, minmax(min(148px, 100%), 1fr));\n  gap: 8px;\n}\n\n.oo-wb-kpi-card {\n  display: flex;\n  flex-direction: column;\n  gap: 3px;\n  padding: 10px 12px;\n  border-radius: 9px;\n  border: 1px solid var(--color-border-secondary, rgba(128, 128, 128, 0.24));\n  background: var(--color-background-secondary, rgba(128, 128, 128, 0.04));\n  color: var(--color-text-primary, var(--dsw-alias-label-primary, inherit));\n  text-align: left;\n  cursor: pointer;\n  font-family: inherit;\n  min-width: 0;\n  transition: border-color 120ms ease, background 120ms ease;\n}\n\n.oo-wb-kpi-card.oo-wb-kpi-static {\n  cursor: default;\n}\n\n.oo-wb-kpi-card:not(.oo-wb-kpi-static):hover {\n  border-color: var(--color-border-info, rgba(9, 105, 218, 0.55));\n  background: var(--color-background-info, rgba(9, 105, 218, 0.08));\n}\n\n.oo-wb-kpi-label {\n  font-size: 11.5px;\n  color: var(--color-text-secondary, var(--dsw-alias-label-secondary, #57606a));\n  overflow: hidden;\n  text-overflow: ellipsis;\n  white-space: nowrap;\n}\n\n.oo-wb-kpi-val {\n  font-size: 18px;\n  font-weight: 700;\n  font-variant-numeric: tabular-nums;\n  line-height: 1.25;\n  word-break: break-word;\n}\n\n.oo-wb-kpi-sub {\n  font-size: 11px;\n  color: var(--color-text-secondary, var(--dsw-alias-label-secondary, #57606a));\n  overflow: hidden;\n  text-overflow: ellipsis;\n  white-space: nowrap;\n}\n\n.oo-wb-section-head {\n  display: flex;\n  align-items: center;\n  justify-content: space-between;\n  gap: 8px;\n  flex-wrap: wrap;\n}\n\n.oo-wb-section-title-wrap {\n  display: flex;\n  align-items: center;\n  gap: 8px;\n  flex-wrap: wrap;\n}\n\n.oo-wb-section-title {\n  font-size: 13.5px;\n  font-weight: 700;\n}\n\n.oo-wb-global-actions {\n  margin-top: 0;\n}\n\n.oo-wb-tools-drawer {\n  display: flex;\n  flex-wrap: wrap;\n  gap: 6px;\n  padding: 8px 10px;\n  border-radius: 8px;\n  border: 1px solid var(--color-border-secondary, rgba(128, 128, 128, 0.24));\n  background: var(--color-background-secondary, rgba(128, 128, 128, 0.04));\n}\n\n.oo-wb-queues {\n  display: flex;\n  flex-direction: column;\n  gap: 8px;\n  min-width: 0;\n}\n\n.oo-wb-empty-queue {\n  padding: 14px 12px;\n  border-radius: 8px;\n  border: 1px dashed var(--color-border-secondary, rgba(128, 128, 128, 0.3));\n  text-align: center;\n}\n\n.oo-wb-table-creates {\n  margin: 0 0 8px;\n  justify-content: flex-end;\n}\n\n.oo-wb-act-col,\n.oo-wb-act-cell {\n  white-space: nowrap;\n  text-align: right;\n}\n\n@media (min-width: 681px) {\n  .oo-table th.oo-wb-act-col,\n  .oo-table td.oo-wb-act-cell {\n    position: sticky;\n    right: 0;\n    z-index: 2;\n    border-left: 1px solid var(--color-border-primary, rgba(128, 128, 128, 0.3));\n    box-shadow: -6px 0 12px -4px rgba(15, 23, 42, 0.16);\n  }\n  .oo-table th.oo-wb-act-col {\n    background: var(--color-background-secondary, #f6f8fa);\n  }\n  .oo-table td.oo-wb-act-cell {\n    background: var(--color-background-primary, #ffffff);\n  }\n  .oo-wb-queue-table td.oo-cell-wrap {\n    max-width: 240px;\n  }\n  .oo-table.oo-table-related {\n    width: 100%;\n    min-width: 100%;\n    table-layout: auto;\n  }\n  .oo-table.oo-table-related th {\n    white-space: nowrap;\n  }\n  .oo-table.oo-table-related td {\n    white-space: normal;\n    word-break: break-word;\n    overflow: visible;\n    text-overflow: clip;\n    min-width: 72px;\n    max-width: 240px;\n  }\n  .oo-table.oo-table-related td:first-child,\n  .oo-table.oo-table-related td:nth-child(2) {\n    white-space: nowrap;\n  }\n  .oo-table.oo-table-entity th,\n  .oo-table.oo-table-entity td {\n    padding: 6px 7px;\n  }\n  .oo-table.oo-table-entity td:not(.oo-wb-act-cell) {\n    max-width: 195px;\n  }\n  .oo-table.oo-table-entity td.oo-wb-act-cell {\n    max-width: none;\n    overflow: visible;\n    width: 1%;\n    white-space: nowrap;\n  }\n  .oo-table.oo-table-entity th:first-child,\n  .oo-table.oo-table-entity td:first-child {\n    position: sticky;\n    left: 0;\n    z-index: 2;\n    white-space: nowrap;\n    border-right: 1px solid var(--color-border-secondary, rgba(128, 128, 128, 0.22));\n    box-shadow: 4px 0 8px -4px rgba(15, 23, 42, 0.12);\n  }\n  .oo-table.oo-table-entity th:first-child {\n    background: var(--color-background-secondary, #f6f8fa);\n  }\n  .oo-table.oo-table-entity td:first-child {\n    background: var(--color-background-primary, #ffffff);\n  }\n  .oo-table.oo-table-entity td.oo-cell-wrap {\n    min-width: 96px;\n    max-width: 215px;\n  }\n}\n\n@media (min-width: 1120px) {\n  .oo-table.oo-table-entity.oo-table-compact {\n    width: 100%;\n    min-width: 100%;\n    table-layout: auto;\n  }\n  .oo-table.oo-table-entity.oo-table-compact th,\n  .oo-table.oo-table-entity.oo-table-compact td {\n    padding: 5px 5px;\n  }\n  .oo-table.oo-table-entity.oo-table-compact th {\n    white-space: normal;\n    line-height: 1.3;\n  }\n  .oo-table.oo-table-entity.oo-table-compact td:not(.oo-wb-act-cell) {\n    white-space: normal;\n    word-break: break-word;\n    overflow: visible;\n    text-overflow: clip;\n    min-width: 44px;\n    max-width: 150px;\n  }\n  .oo-table.oo-table-entity.oo-table-compact td.oo-wb-act-cell {\n    max-width: none;\n    width: 1%;\n    white-space: nowrap;\n  }\n  .oo-table.oo-table-entity.oo-table-compact td .oo-att-chip {\n    max-width: 120px;\n  }\n  .oo-table.oo-table-entity.oo-table-compact td:first-child {\n    white-space: nowrap;\n  }\n}\n\n.oo-wb-row-actions {\n  display: inline-flex;\n  align-items: center;\n  gap: 5px;\n  flex-wrap: nowrap;\n}\n\n.oo-wb-row-actions .oo-btn {\n  white-space: nowrap;\n  flex-shrink: 0;\n}\n\n.oo-table th.oo-wb-act-col,\n.oo-table td.oo-wb-act-cell {\n  white-space: nowrap;\n  width: 1%;\n  max-width: none;\n  overflow: visible;\n}\n\n.oo-wb-queue-table .oo-btn {\n  white-space: nowrap;\n  flex-shrink: 0;\n}\n\n.oo-ref-link {\n  cursor: pointer;\n  color: var(--color-text-info, #0969da);\n  border-color: var(--color-border-info, rgba(9, 105, 218, 0.45));\n  background: var(--color-background-info, rgba(9, 105, 218, 0.1));\n  font-family: inherit;\n}\n\n.oo-ref-link:hover {\n  filter: brightness(0.95);\n}\n\n.oo-table-scroll-cue {\n  display: inline-block;\n  font-size: 11px;\n  font-weight: 600;\n  color: var(--color-text-info, #0969da);\n  background: var(--color-background-info, rgba(9, 105, 218, 0.08));\n  border: 1px solid var(--color-border-info, rgba(9, 105, 218, 0.28));\n  border-radius: 999px;\n  padding: 2px 9px;\n  margin-bottom: 5px;\n}\n\n.oo-btn-sm {\n  padding: 3px 8px;\n  font-size: 11px;\n  line-height: 1.35;\n}\n\n/* Auto-collapse sidebar to compact top navigation strip on narrow panes (DSH <= 560px / mobile) */\n@media (max-width: 680px) {\n  .oo-wb-layout {\n    grid-template-columns: minmax(0, 1fr);\n    gap: 8px;\n  }\n  .oo-wb-sidebar {\n    flex-direction: row;\n    flex-wrap: wrap;\n    align-items: center;\n    gap: 4px;\n    padding: 6px;\n  }\n  .oo-wb-nav-group {\n    flex-direction: row;\n    flex-wrap: wrap;\n    align-items: center;\n    gap: 4px;\n  }\n  .oo-wb-nav-group-title {\n    padding: 2px 4px;\n  }\n  .oo-wb-nav-item {\n    width: auto;\n    padding: 4px 8px;\n  }\n  .oo-switcher-current {\n    flex: 1 1 100%;\n    white-space: normal;\n    overflow: visible;\n    text-overflow: clip;\n  }\n}\n\n@container (max-width: 560px) {\n  .oo-table.oo-table-entity.oo-table-compact,\n  .oo-table.oo-table-related {\n    width: max-content;\n    min-width: 100%;\n  }\n  .oo-table th.oo-wb-act-col,\n  .oo-table td.oo-wb-act-cell,\n  .oo-table.oo-table-entity th:first-child,\n  .oo-table.oo-table-entity td:first-child {\n    position: static;\n    box-shadow: none;\n    border-left: none;\n    border-right: none;\n  }\n  .oo-wb-layout {\n    grid-template-columns: minmax(0, 1fr);\n    gap: 8px;\n  }\n  .oo-wb-sidebar {\n    flex-direction: row;\n    flex-wrap: wrap;\n    align-items: center;\n    gap: 4px;\n    padding: 6px;\n  }\n  .oo-wb-nav-group {\n    flex-direction: row;\n    flex-wrap: wrap;\n    align-items: center;\n    gap: 4px;\n  }\n  .oo-wb-nav-group-title {\n    padding: 2px 4px;\n  }\n  .oo-wb-nav-item {\n    width: auto;\n    padding: 4px 8px;\n  }\n  .oo-switcher-current {\n    flex: 1 1 100%;\n    white-space: normal;\n    overflow: visible;\n    text-overflow: clip;\n  }\n}\n\n/* =========================================================================\n   Enterprise 3-Piece Essentials (CSV/Excel, Attachments, Print/PDF) + Mobile\n   ========================================================================= */\n.oo-enterprise-bar {\n  display: flex;\n  flex-wrap: wrap;\n  align-items: center;\n  gap: 6px;\n  margin: 6px 0 8px;\n}\n\n.oo-enterprise-bar-detail {\n  justify-content: flex-end;\n  margin-top: 0;\n}\n\n.oo-import-drawer {\n  margin: 6px 0 10px;\n  padding: 10px 12px;\n  border-radius: 9px;\n  border: 1px solid var(--color-border-secondary, rgba(128, 128, 128, 0.28));\n  background: var(--color-background-secondary, rgba(128, 128, 128, 0.04));\n  display: flex;\n  flex-direction: column;\n  gap: 8px;\n}\n\n.oo-import-result {\n  display: flex;\n  flex-direction: column;\n  gap: 4px;\n}\n\n.oo-att-box {\n  display: flex;\n  flex-direction: column;\n  gap: 6px;\n  padding: 8px 10px;\n  border-radius: 8px;\n  border: 1px dashed var(--color-border-secondary, rgba(128, 128, 128, 0.35));\n  background: var(--color-background-secondary, rgba(128, 128, 128, 0.03));\n}\n\n.oo-att-status {\n  display: flex;\n  align-items: center;\n  gap: 6px;\n  flex-wrap: wrap;\n}\n\n.oo-att-hint {\n  font-size: 11.5px;\n  color: var(--color-text-secondary, var(--dsw-alias-label-secondary, #57606a));\n}\n\n.oo-att-thumb {\n  max-width: 180px;\n  max-height: 120px;\n  border-radius: 6px;\n  border: 1px solid var(--color-border-secondary, rgba(128, 128, 128, 0.28));\n  object-fit: contain;\n}\n\n.oo-file-picker {\n  position: relative;\n  display: inline-flex;\n  align-items: center;\n  gap: 6px;\n}\n\n.oo-sr-file-input {\n  position: absolute;\n  width: 1px;\n  height: 1px;\n  padding: 0;\n  margin: -1px;\n  overflow: hidden;\n  clip: rect(0, 0, 0, 0);\n  white-space: nowrap;\n  border: 0;\n}\n\n.oo-att-chip {\n  max-width: 155px;\n  white-space: nowrap;\n  overflow: hidden;\n  text-overflow: ellipsis;\n  vertical-align: middle;\n}\n\n.oo-att-modal {\n  position: fixed;\n  inset: 0;\n  z-index: 9999;\n  background: rgba(15, 23, 42, 0.56);\n  display: flex;\n  align-items: center;\n  justify-content: center;\n  padding: 16px;\n}\n\n.oo-att-modal-box {\n  width: min(860px, 100%);\n  max-height: 90vh;\n  overflow: auto;\n  background: var(--color-background-primary, #ffffff);\n  color: var(--color-text-primary, #0f172a);\n  border-radius: 12px;\n  padding: 14px;\n  display: flex;\n  flex-direction: column;\n  gap: 10px;\n  box-shadow: 0 20px 50px rgba(15, 23, 42, 0.25);\n}\n\n.oo-att-modal-img {\n  width: auto;\n  height: auto;\n  max-width: 100%;\n  max-height: 72vh;\n  align-self: center;\n  object-fit: contain;\n  border-radius: 8px;\n}\n\n.oo-print-iframe {\n  width: 100%;\n  height: 70vh;\n  border: 1px solid var(--color-border-secondary, rgba(128, 128, 128, 0.28));\n  border-radius: 8px;\n  background: #ffffff;\n}\n\n@media (max-width: 768px) {\n  .oo-form-grid,\n  .oo-grid {\n    grid-template-columns: minmax(0, 1fr);\n  }\n  .oo-actions .oo-btn,\n  .oo-enterprise-bar .oo-btn {\n    min-height: 36px;\n  }\n}\n\n@media print {\n  .oo-topbar,\n  .oo-switcher-bar,\n  .oo-wb-sidebar,\n  .oo-actions,\n  .oo-enterprise-bar,\n  .oo-toolbar,\n  .oo-facet-row,\n  .oo-banner,\n  .oo-status-banner {\n    display: none !important;\n  }\n  .oo-wb-layout {\n    display: block !important;\n  }\n}\n";
var DSH_EXTRA_CSS = `
.${WRAP_CLASS} { margin: 10px 0; scroll-margin-bottom: 120px; }
.oo-dsh-sidebar-root {
  width: 100%; max-width: 100%; min-width: 0; height: 100%; min-height: 0;
  container-type: inline-size; box-sizing: border-box; display: flex; flex-direction: column;
  overflow-y: auto; overflow-x: hidden; padding: 8px 10px 24px;
  --color-background-primary: var(--dsw-alias-bg-base, transparent);
  --color-background-secondary: var(--dsw-alias-bg-subtle, rgba(128, 128, 128, 0.08));
  --color-text-primary: var(--dsw-alias-label-primary, inherit);
  --color-text-secondary: var(--dsw-alias-label-secondary, #57606a);
  --color-border-primary: var(--dsw-alias-border-primary, rgba(128, 128, 128, 0.35));
  --color-border-secondary: var(--dsw-alias-border-secondary, rgba(128, 128, 128, 0.24));
  --color-text-info: var(--dsw-alias-brand-primary, #0969da);
  --color-border-info: var(--dsw-alias-brand-border, rgba(9, 105, 218, 0.45));
  --color-background-info: var(--dsw-alias-brand-bg, rgba(9, 105, 218, 0.1));
  --color-text-danger: var(--dsw-alias-danger-text, #b91c1c);
  --color-border-danger: var(--dsw-alias-danger-border, rgba(185, 28, 28, 0.5));
  --color-background-danger: var(--dsw-alias-danger-bg, rgba(220, 38, 38, 0.12));
  --color-text-warning: var(--dsw-alias-warning-text, #854d0e);
  --color-border-warning: var(--dsw-alias-warning-border, rgba(180, 83, 9, 0.5));
  --color-background-warning: var(--dsw-alias-warning-bg, rgba(217, 119, 6, 0.14));
  --color-text-success: var(--dsw-alias-success-text, #15803d);
  --color-border-success: var(--dsw-alias-success-border, rgba(21, 128, 61, 0.5));
  --color-background-success: var(--dsw-alias-success-bg, rgba(22, 163, 74, 0.14));
  color: var(--dsw-alias-label-primary, var(--color-text-primary, inherit));
  background: var(--dsw-alias-bg-base, var(--color-background-primary, transparent));
}
body.dark .oo-dsh-sidebar-root,
.dark .oo-dsh-sidebar-root,
.dsh-dark .oo-dsh-sidebar-root,
[data-theme="dark"] .oo-dsh-sidebar-root {
  --color-background-primary: var(--dsw-alias-bg-base, #0d1117);
  --color-background-secondary: var(--dsw-alias-bg-subtle, #161b22);
  --color-text-secondary: var(--dsw-alias-label-secondary, #adbac7);
  --color-text-info: var(--dsw-alias-brand-primary, #79c0ff);
  --color-border-info: var(--dsw-alias-brand-border, rgba(88, 166, 255, 0.5));
  --color-background-info: var(--dsw-alias-brand-bg, rgba(88, 166, 255, 0.16));
  --color-text-danger: var(--dsw-alias-danger-text, #ff7b72);
  --color-border-danger: var(--dsw-alias-danger-border, rgba(255, 123, 114, 0.55));
  --color-background-danger: var(--dsw-alias-danger-bg, rgba(248, 81, 73, 0.18));
  --color-text-warning: var(--dsw-alias-warning-text, #e3b341);
  --color-border-warning: var(--dsw-alias-warning-border, rgba(227, 179, 65, 0.55));
  --color-background-warning: var(--dsw-alias-warning-bg, rgba(210, 153, 34, 0.2));
  --color-text-success: var(--dsw-alias-success-text, #56d364);
  --color-border-success: var(--dsw-alias-success-border, rgba(86, 211, 100, 0.55));
  --color-background-success: var(--dsw-alias-success-bg, rgba(46, 160, 67, 0.18));
}
@media (prefers-color-scheme: dark) {
  body:not(.light):not([data-theme="light"]) .oo-dsh-sidebar-root {
    --color-text-secondary: var(--dsw-alias-label-secondary, #adbac7);
    --color-text-info: var(--dsw-alias-brand-primary, #79c0ff);
    --color-text-danger: var(--dsw-alias-danger-text, #ff7b72);
    --color-border-danger: var(--dsw-alias-danger-border, rgba(255, 123, 114, 0.55));
    --color-background-danger: var(--dsw-alias-danger-bg, rgba(248, 81, 73, 0.18));
    --color-text-warning: var(--dsw-alias-warning-text, #e3b341);
    --color-border-warning: var(--dsw-alias-warning-border, rgba(227, 179, 65, 0.55));
    --color-background-warning: var(--dsw-alias-warning-bg, rgba(210, 153, 34, 0.2));
    --color-text-success: var(--dsw-alias-success-text, #56d364);
  }
}
.oo-dsh-sidebar-root * { box-sizing: border-box; }
.oo-dsh-sidebar-root .oo-shell,
.oo-dsh-sidebar-root .oo-card-wrap,
.oo-dsh-sidebar-root .oo-body { width: 100%; max-width: 100%; min-width: 0; }
.oo-dsh-sidebar-root .oo-head { flex-wrap: wrap; }
.oo-dsh-sidebar-root .oo-title { min-width: 0; word-break: break-word; }
.oo-dsh-inline-bar {
  display: flex; align-items: center; justify-content: flex-end; gap: 6px;
  padding: 5px 10px; border-top: 1px solid var(--color-border-secondary, rgba(128,128,128,.2));
  background: var(--color-background-secondary, rgba(128,128,128,.04));
}
`;
function ensureStyles(doc = document) {
  if (styleEl && styleEl.isConnected)
    return;
  const style = doc.createElement("style");
  style.setAttribute("data-plugin", "dsh-openontology-m0");
  style.textContent = `${SHARED_CSS}
${DSH_EXTRA_CSS}`;
  if (doc.head)
    doc.head.appendChild(style);
  styleEl = style;
}
function submitPromptToDshComposer(text) {
  const prompt = String(text || "").trim();
  if (!prompt || typeof document === "undefined")
    return false;
  const rich = document.querySelector('[data-composer-input][contenteditable="true"]') || document.querySelector("[data-composer-input]") || document.querySelector('[contenteditable="true"][role="textbox"]');
  if (rich) {
    try {
      if (typeof rich.focus === "function")
        rich.focus();
      if (typeof ClipboardEvent === "function" && typeof DataTransfer === "function") {
        const dt = new DataTransfer;
        dt.setData("text/plain", prompt);
        rich.dispatchEvent(new ClipboardEvent("paste", { bubbles: true, cancelable: true, clipboardData: dt }));
      } else {
        rich.textContent = prompt;
        rich.dispatchEvent(new Event("input", { bubbles: true }));
      }
      if (typeof KeyboardEvent === "function") {
        rich.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", code: "Enter", bubbles: true, cancelable: true }));
      }
      return true;
    } catch {}
  }
  const ta = document.querySelector("textarea");
  if (ta) {
    ta.value = prompt;
    ta.dispatchEvent(new Event("input", { bubbles: true }));
    if (typeof ta.focus === "function")
      ta.focus();
    return true;
  }
  return false;
}
function createDshBridge({ fetchImpl, sendMessageImpl, allowFocusSync = false, clientId = null } = {}) {
  const doFetch = fetchImpl || (typeof fetch === "function" ? fetch.bind(globalThis) : null);
  const doSend = sendMessageImpl || submitPromptToDshComposer;
  const effClientId = String(clientId || `oo_tab_${Math.random().toString(36).slice(2, 10)}`);
  let cachedToken = "";
  async function ensureToken() {
    if (cachedToken || !doFetch)
      return cachedToken;
    try {
      const hResp = await doFetch("/api/oo-m0/health", { method: "GET" });
      if (hResp && hResp.ok) {
        const hData = await hResp.json();
        if (hData && typeof hData.bridgeToken === "string") {
          cachedToken = hData.bridgeToken;
        }
      }
    } catch {}
    return cachedToken;
  }
  return {
    clientId: effClientId,
    async callServerTool({ name: toolName, arguments: args }) {
      if (!doFetch)
        throw new Error("当前环境不支持直接调用后端工具");
      const token = await ensureToken();
      const headers = { "Content-Type": "application/json" };
      if (token)
        headers["X-OO-M0-Token"] = token;
      const resp = await doFetch("/api/oo-m0/call-tool", {
        method: "POST",
        headers,
        body: JSON.stringify({ name: toolName, arguments: args || {} })
      });
      const data = await resp.json();
      if (!resp.ok || data.ok === false) {
        return {
          isError: true,
          content: [{ type: "text", text: JSON.stringify({ ok: false, error: data.error || "BRIDGE_ERROR", message: data.message || `HTTP ${resp.status}` }) }]
        };
      }
      return data.result;
    },
    canSendMessage: () => true,
    sendMessage: (text) => {
      doSend(text);
      return Promise.resolve({});
    },
    async updateModelContext(text) {
      if (!allowFocusSync || !doFetch)
        return;
      try {
        const token = await ensureToken();
        const headers = { "Content-Type": "application/json" };
        if (token)
          headers["X-OO-M0-Token"] = token;
        await doFetch("/api/oo-m0/focus-context", {
          method: "POST",
          headers,
          body: JSON.stringify({ text: String(text || ""), clientId: effClientId })
        });
      } catch {}
    }
  };
}
function parseCardFromPre(pre) {
  const code = (pre && pre.querySelector ? pre.querySelector("code") : null) || pre;
  const raw = String(code && code.textContent || "").trim();
  if (!raw || !raw.startsWith("{") || !raw.includes(CARD_SCHEMA))
    return null;
  try {
    const obj = JSON.parse(raw);
    if (obj && obj.schema === CARD_SCHEMA && obj.card_type)
      return { raw, card: obj };
  } catch {
    return null;
  }
  return null;
}
function renderCardElement(card, { doc = document, bridge = null, onOpenSidebar = null } = {}) {
  ensureStyles(doc);
  const wrap = doc.createElement("div");
  wrap.className = WRAP_CLASS;
  const host = doc.createElement("div");
  wrap.appendChild(host);
  const effBridge = bridge || createDshBridge({ allowFocusSync: false });
  const controller = createM0CardController({ root: host, doc, bridge: effBridge });
  controller.applyToolResult({ structuredContent: { ok: true, data: { card } } });
  if (typeof onOpenSidebar === "function") {
    const foot = doc.createElement("div");
    foot.className = "oo-dsh-inline-bar";
    const openBtn = doc.createElement("button");
    openBtn.type = "button";
    openBtn.className = "oo-btn oo-btn-primary";
    openBtn.textContent = "\uD83D\uDCCC 在右侧工作台打开";
    openBtn.addEventListener("click", () => onOpenSidebar(card));
    foot.appendChild(openBtn);
    wrap.appendChild(foot);
  }
  wrap._ooController = controller;
  return wrap;
}
function processBlock(pre, parsed, opts = {}) {
  const parent = pre && pre.parentNode;
  if (!parent)
    return;
  const cardEl = renderCardElement(parsed.card, opts);
  const prevDisplay = pre.style ? pre.style.display : "";
  if (pre.style)
    pre.style.display = "none";
  parent.insertBefore(cardEl, pre);
  processed.set(pre, {
    raw: parsed.raw,
    el: cardEl,
    cleanup() {
      if (cardEl.parentNode)
        cardEl.remove();
      if (pre.style)
        pre.style.display = prevDisplay;
      processed.delete(pre);
    }
  });
}
function registerRightSidebar(ctx, hostRequire) {
  if (!ctx || typeof ctx.inject !== "function")
    return () => {};
  let React = null;
  try {
    React = typeof hostRequire === "function" ? hostRequire("react") : null;
  } catch {
    React = null;
  }
  if (!React || typeof React.createElement !== "function")
    return () => {};
  const h = React.createElement;
  const bridge = createDshBridge({ allowFocusSync: true });
  let activeSidebarRight = null;
  let activeWorkbenchCtrl = null;
  let pendingSidebarCard = null;
  function WorkbenchTabTitle() {
    return h("span", { style: { display: "inline-flex", alignItems: "center", gap: "5px" } }, "\uD83E\uDDE9 业务工作台");
  }
  function WorkbenchTabBody() {
    const mountRef = React.useRef(null);
    React.useEffect(() => {
      const el = mountRef.current;
      if (!el)
        return;
      ensureStyles(document);
      const ctrl = createM0CardController({ root: el, doc: document, bridge });
      activeWorkbenchCtrl = ctrl;
      ctrl.render();
      if (pendingSidebarCard) {
        const toOpen = pendingSidebarCard;
        pendingSidebarCard = null;
        ctrl.applyToolResult({ structuredContent: { ok: true, data: { card: toOpen } } });
      } else {
        bridge.callServerTool({ name: "open_m0_workbench", arguments: {} }).then((res) => ctrl.applyToolResult(res)).catch(() => {});
      }
      ctrl.startFocusPolling(window, document, 2500);
      return () => {
        if (activeWorkbenchCtrl === ctrl)
          activeWorkbenchCtrl = null;
        ctrl.stopFocusPolling();
      };
    }, []);
    return h("div", { ref: mountRef, className: "oo-dsh-sidebar-root" });
  }
  ctx.inject(["sidebarRight", "sidebarRightTabs", "slots"], (scope) => {
    try {
      activeSidebarRight = scope.sidebarRight || null;
      if (scope.sidebarRightTabs && typeof scope.sidebarRightTabs.register === "function") {
        scope.effect(() => scope.sidebarRightTabs.register({
          id: WORKBENCH_TAB_ID,
          kind: WORKBENCH_TAB_KIND,
          multiple: false,
          keepMounted: true,
          priority: "extension",
          title: () => "业务工作台",
          guide: [
            {
              id: "open",
              order: 35,
              title: () => "企业业务工作台",
              description: () => "可视化业务单据、台账与审批工作台（与左侧对话实时联动）"
            }
          ]
        }), "dsh-openontology-m0.sidebar-type");
      }
      if (scope.slots && typeof scope.slots.inject === "function") {
        scope.effect(() => scope.slots.inject("sidebar.right.pane.tab", () => scope.slots.register({ name: "sidebar.right.pane.tab", key: WORKBENCH_TAB_ID }, WorkbenchTabBody)), "dsh-openontology-m0.sidebar-body");
        scope.effect(() => scope.slots.inject("sidebar.right.pane.tab.title", () => scope.slots.register({ name: "sidebar.right.pane.tab.title", key: WORKBENCH_TAB_ID }, WorkbenchTabTitle)), "dsh-openontology-m0.sidebar-title");
      }
    } catch (err) {
      if (typeof console !== "undefined" && console.error) {
        console.error("[dsh-openontology-m0] sidebar registration error:", err);
      }
    }
  });
  return (card) => {
    if (card && typeof card === "object") {
      if (activeWorkbenchCtrl) {
        activeWorkbenchCtrl.applyToolResult({ structuredContent: { ok: true, data: { card } } });
      } else {
        pendingSidebarCard = card;
      }
    }
    try {
      if (activeSidebarRight && typeof activeSidebarRight.openTab === "function") {
        activeSidebarRight.openTab(WORKBENCH_TAB_KIND);
      } else if (activeSidebarRight && typeof activeSidebarRight.openTabFromTarget === "function") {
        activeSidebarRight.openTabFromTarget(WORKBENCH_TAB_KIND);
      }
    } catch {}
  };
}
function apply(ctx, hostRequire) {
  let openSidebar = null;
  try {
    openSidebar = registerRightSidebar(ctx, hostRequire);
  } catch (err) {
    if (typeof console !== "undefined" && console.error) {
      console.error("[dsh-openontology-m0] init sidebar failed:", err);
    }
  }
  const bridge = createDshBridge({ allowFocusSync: false });
  const scan = () => {
    for (const [pre, rec] of [...processed.entries()]) {
      if (!pre.isConnected)
        rec.cleanup();
    }
    if (typeof document === "undefined" || typeof document.querySelectorAll !== "function")
      return;
    for (const pre of document.querySelectorAll("pre")) {
      if (pre.classList && pre.classList.contains("oo-json"))
        continue;
      if (typeof pre.closest === "function" && (pre.closest("." + WRAP_CLASS) || pre.closest(".oo-dsh-sidebar-root")))
        continue;
      const parsed = parseCardFromPre(pre);
      if (!parsed)
        continue;
      const existing = processed.get(pre);
      if (existing) {
        if (existing.raw !== parsed.raw) {
          existing.cleanup();
          processBlock(pre, parsed, { bridge, onOpenSidebar: openSidebar });
        }
        continue;
      }
      processBlock(pre, parsed, { bridge, onOpenSidebar: openSidebar });
    }
  };
  if (ctx && typeof ctx.effect === "function") {
    ctx.effect(() => {
      ensureStyles(document);
      scan();
      const timer = setInterval(scan, 1500);
      let observer = null;
      let debounceTimer = null;
      const scheduleScan = () => {
        if (debounceTimer !== null)
          return;
        debounceTimer = setTimeout(() => {
          debounceTimer = null;
          scan();
        }, 250);
      };
      if (typeof MutationObserver === "function" && document.body) {
        observer = new MutationObserver(() => scheduleScan());
        observer.observe(document.body, { childList: true, subtree: true, characterData: true });
      }
      return () => {
        clearInterval(timer);
        if (debounceTimer !== null)
          clearTimeout(debounceTimer);
        if (observer)
          observer.disconnect();
        for (const rec of [...processed.values()])
          rec.cleanup();
        if (styleEl && styleEl.isConnected && styleEl.parentNode)
          styleEl.parentNode.removeChild(styleEl);
        styleEl = null;
      };
    });
  }
}

    const __raw = module.exports;
    return Object.assign({}, __raw, {
      apply: (ctx) => (typeof __raw.apply === "function" ? __raw.apply(ctx, hostRequire) : undefined),
    });
  }
});
