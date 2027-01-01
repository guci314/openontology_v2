/**
 * Virtual Society Workbench & Multi-Ontology Registry Panel (RFC-0010 §4).
 *
 * 100% Domain-Agnostic M2 UI (ZERO industry/entity hardcoding).
 * Works seamlessly in both Antigravity MCP Apps iframe and DSH narrow side panes:
 *   1. 已注册主体名录（自然人登记主机与个人主权主体 / 法人与企业主体 / 公共与制度机构）
 *   2. 从本体论注册表实例化新世界（支持勾选 1 个或 N 个本体论组合校验与实例化）
 *   3. 全社会跨世界绑定与撤权审计（对内进驻 vs 对下依赖 + 权威吊销表）
 */

const CAT_LABELS = {
  "": "全部",
  individual: "自然人",
  enterprise: "法人企业",
  institution: "制度机构",
};

const SOURCE_LABELS = {
  workspace: "工作区蓝图",
  stdlib: "标准本体库",
};

const STATUS_ZH = {
  active: { text: "正常存续", cls: "oo-pill oo-pill-ok" },
  pending: { text: "待确认", cls: "oo-pill oo-pill-warn" },
  suspended: { text: "已暂停", cls: "oo-pill oo-pill-warn" },
  revoked: { text: "已解除", cls: "oo-pill oo-pill-err" },
  archived: { text: "已注销", cls: "oo-pill oo-pill-err" },
  insolvent: { text: "资不抵债", cls: "oo-pill oo-pill-err" },
};

const SKILL_ZH = {
  general: "普工",
  skilled: "技工",
  engineer: "工程师",
  executive: "高管",
};

const CLEARING_STATUS_ZH = {
  delivered: { text: "已清算", cls: "oo-pill oo-pill-ok" },
  pending: { text: "在途待清算", cls: "oo-pill oo-pill-warn" },
  unknown_outcome: { text: "在途待清算", cls: "oo-pill oo-pill-warn" },
  definite_reject: { text: "拒收已退回", cls: "oo-pill oo-pill-err" },
  compensated: { text: "已冲正退回", cls: "oo-pill oo-pill-warn" },
};

const COLLAB_STATUS_ZH = {
  delivered: { text: "已送达", cls: "oo-pill oo-pill-ok" },
  pending: { text: "在途待送达", cls: "oo-pill oo-pill-warn" },
  unknown_outcome: { text: "在途待送达", cls: "oo-pill oo-pill-warn" },
  definite_reject: { text: "拒收已退回", cls: "oo-pill oo-pill-err" },
  compensated: { text: "已冲正退回", cls: "oo-pill oo-pill-warn" },
};

const COLLAB_VERB_ZH = [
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
  [/(^|_)(create|issue|open|init|start)(_|$)/i, "创建派发"],
];

const MAX_VISIBLE_ROLES = 3;

function formatWorldRef(displayName, uri, isRegistered) {
  const rawUri = String(uri || "").trim();
  const dn = String(displayName || "").trim();
  if (dn && dn !== rawUri) return dn;
  if (!rawUri) return "-";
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
  if (lbl && lbl !== raw) return lbl;
  return raw || "-";
}

function formatCollaborationEvent(flow) {
  const explicit = String((flow && flow.operation_label) || "").trim();
  if (explicit) return explicit;
  const op = String((flow && flow.operation) || "").trim();
  if (op) {
    for (const [pat, zh] of COLLAB_VERB_ZH) {
      if (pat.test(op)) return zh;
    }
  }
  return "业务协同事件";
}

function formatClearingAmount(raw) {
  const s = String(raw || "").trim();
  if (!s) return "";
  const num = Number(s);
  if (!Number.isFinite(num)) return `¥${s}`;
  return `¥${num.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

function formatFlowTime(iso) {
  const s = String(iso || "").trim();
  if (!s) return "";
  const m = s.match(/^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})/);
  return m ? `${m[1]} ${m[2]}` : s;
}

const NEGOTIATION_STATUS_ZH = {
  OPEN: { text: "洽谈中", cls: "oo-pill oo-pill-info" },
  WAITING_STAFF: { text: "待人工接管", cls: "oo-pill oo-pill-warn" },
  AGREED: { text: "已达成", cls: "oo-pill oo-pill-ok" },
  COMPLETED: { text: "已达成", cls: "oo-pill oo-pill-ok" },
  REJECTED: { text: "已终止", cls: "oo-pill oo-pill-err" },
  CLOSED: { text: "已完结", cls: "oo-pill" },
};

function cleanNegotiationPreview(raw) {
  const s = String(raw || "");
  if (!s) return "";
  return s
    .replace(/\r\n/g, "\n")
    .split("\n")
    .map((ln) => ln.trim())
    .filter((ln) => ln && !/^\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?$/.test(ln))
    .map((ln) => ln.replace(/^#{1,6}\s+/, "").replace(/^>\s*/, "").replace(/^[-*+]\s+/, ""))
    .join(" ")
    .replace(/\[([^\]]+)\]\([^)]+\)/g, "$1")
    .replace(/[`*_~]+/g, "")
    .replace(/\|/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

function renderNegotiationThreadsSection(el, threads, onInspectThread) {
  const list = Array.isArray(threads) ? threads : [];
  if (list.length === 0) return null;
  const sec = el("div", "oo-soc-negotiation-sec");
  sec.setAttribute("data-oo-society-negotiations", "1");
  sec.appendChild(el("div", "oo-sec-title", `💬 主体间洽谈实录（${list.length}）`));
  const rowsWrap = el("div", "oo-soc-flow-list");
  for (const t of list) {
    const row = el("div", "oo-soc-flow-row oo-soc-neg-row");
    row.setAttribute("data-oo-negotiation-thread", t.thread_id || "");
    const main = el("div", "oo-soc-flow-main");
    const targetLabel = t.public_role_label
      ? `${t.target_display_name || t.target_world_uri || "-"} · ${t.public_role_label}`
      : t.target_display_name || t.target_world_uri || "-";
    const titleLine = el("div", "oo-soc-neg-title-line");
    titleLine.appendChild(
      el("span", "oo-soc-flow-route", `${t.caller_display_name || t.caller_world_uri || "-"} ↔ ${targetLabel}`)
    );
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
    if (ts) meta.appendChild(el("span", "oo-soc-flow-time", ts));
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
  sec.appendChild(el("div", "oo-sec-title", `💱 跨世界清算与协同流水（${list.length}）`));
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
    const leftDisp = isMonetary
      ? f.payer_display_name || f.from_display_name || formatWorldRef("", f.payer_world_uri || f.from_world_uri)
      : f.from_display_name || formatWorldRef("", f.from_world_uri);
    const rightDisp = isMonetary
      ? f.payee_display_name || f.to_display_name || formatWorldRef("", f.payee_world_uri || f.to_world_uri)
      : f.to_display_name || formatWorldRef("", f.to_world_uri);
    const routeLine = el("div", "oo-soc-flow-route-line");
    routeLine.appendChild(
      el("span", isMonetary ? "oo-pill oo-pill-info oo-soc-flow-kind" : "oo-pill oo-soc-flow-kind", isMonetary ? "资金清算" : "业务协同")
    );
    routeLine.appendChild(el("span", "oo-soc-flow-route", `${leftDisp} → ${rightDisp}`));
    main.appendChild(routeLine);
    if (!isMonetary) {
      const evtLabel = formatCollaborationEvent(f);
      const evtEl = el("div", "oo-kv oo-soc-flow-event", `事件类型：${evtLabel}（非资金流水）`);
      const techRef = [f.interface_name, f.operation].filter(Boolean).join(".");
      if (techRef) evtEl.title = techRef;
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
    if (ts) meta.appendChild(el("span", "oo-soc-flow-time", ts));
    row.append(main, meta);
    rowsWrap.appendChild(row);
  }
  sec.appendChild(rowsWrap);
  return sec;
}

export function createSocietyCallbacks({ state, bridge, extractToolPayload, applyToolResult, render }) {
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
        deletingId: "",
      };
    }
    if (!state._societyUi.selectedLabels || typeof state._societyUi.selectedLabels !== "object") {
      state._societyUi.selectedLabels = {};
    }
    return state._societyUi;
  };

  const loadSociety = async () => {
    if (!bridge || typeof bridge.callServerTool !== "function") return;
    const mySeq = (state._societyLoadReqSeq || 0) + 1;
    state._societyLoadReqSeq = mySeq;
    state._societyLoading = true;
    state._societyError = "";
    render();
    try {
      const res = extractToolPayload(
        await bridge.callServerTool({
          name: "world_ops",
          arguments: { op: "society_overview", ui_initiated: true },
        })
      );
      if (mySeq !== state._societyLoadReqSeq) return;
      state._societyLoading = false;
      if (res.error) {
        state._societyError = res.error.message || "无法加载虚拟社会总览";
        state._societyNotice = "";
      } else {
        const d = res.data || {};
        if (d.society) state.societyOverview = d.society;
        if (Array.isArray(d.sessions)) state.sessions = d.sessions;
      }
    } catch (err) {
      if (mySeq !== state._societyLoadReqSeq) return;
      state._societyLoading = false;
      state._societyError = (err && err.message) || "无法加载虚拟社会总览";
      state._societyNotice = "";
    }
    render();
  };

  const loadRegistry = async () => {
    if (!bridge || typeof bridge.callServerTool !== "function") return;
    const ui = ensureUi();
    const mySeq = (state._societyRegReqSeq || 0) + 1;
    state._societyRegReqSeq = mySeq;
    state._societyRegLoading = true;
    state._societyError = "";
    render();
    try {
      const args = { op: "list_ontology_registry", ui_initiated: true };
      if (ui.query && ui.query.trim()) args.query = ui.query.trim();
      if (ui.category) args.category = ui.category;
      const res = extractToolPayload(await bridge.callServerTool({ name: "world_ops", arguments: args }));
      if (mySeq !== state._societyRegReqSeq) return;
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
            if (lbl) ui.selectedLabels[item.ontology_id] = lbl;
          }
        }
      }
    } catch (err) {
      if (mySeq !== state._societyRegReqSeq) return;
      state._societyRegLoading = false;
      state._societyError = (err && err.message) || "无法加载本体论注册表";
      state._societyNotice = "";
    }
    render();
  };

  const instantiateWorld = async () => {
    if (!bridge || typeof bridge.callServerTool !== "function") return;
    if (state._societySubmitting) return;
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
        ui_initiated: true,
      };
      if (ui.displayName && ui.displayName.trim()) args.display_name = ui.displayName.trim();
      if (rawInstId) args.instance_id = rawInstId;
      if (ui.targetCategory) args.category = ui.targetCategory;
      const res = extractToolPayload(await bridge.callServerTool({ name: "world_ops", arguments: args }));
      state._societySubmitting = false;
      if (res.error) {
        state._societyError = res.error.message || "实例化世界模型失败";
        state._societyNotice = "";
        ui.lastCreated = null;
      } else {
        const d = res.data || {};
        if (d.society) state.societyOverview = d.society;
        if (Array.isArray(d.sessions)) state.sessions = d.sessions;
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
      state._societyError = (err && err.message) || "实例化世界模型失败";
      state._societyNotice = "";
      ui.lastCreated = null;
    }
    render();
  };

  const openWorld = async ({ instance_id = "", world_uri = "", role = "", actor_id = "", surface = "" } = {}) => {
    if (!bridge || typeof bridge.callServerTool !== "function") return;
    if (state._societyOpening) return;
    const ui = ensureUi();
    state._societyOpening = true;
    state._societyLoading = true;
    state._societyError = "";
    state._societyNotice = "";
    ui.lastCreated = null;
    render();
    try {
      const args = { op: "open_society_world", ui_initiated: true };
      if (instance_id) args.instance_id = instance_id;
      if (world_uri) args.world_uri = world_uri;
      if (role) args.role = role;
      if (actor_id) args.actor_id = actor_id;
      if (surface) args.surface = surface;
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
      if (state._counterChat) state._counterChat.open = false;
      if (state._staffQueue) state._staffQueue.open = false;
      state.history = [];
      applyToolResult(rawRes);
    } catch (err) {
      state._societyOpening = false;
      state._societyLoading = false;
      state._societyError = (err && err.message) || "无法进入该世界工作台";
      state._societyNotice = "";
      render();
    }
  };

  const deleteWorld = async (w) => {
    if (!bridge || typeof bridge.callServerTool !== "function" || !w || !w.instance_id) return;
    const ui = ensureUi();
    if (ui.deletingId) return;
    ui.deletingId = w.instance_id;
    state._societyError = "";
    state._societyNotice = "";
    ui.lastCreated = null;
    render();
    try {
      const res = extractToolPayload(
        await bridge.callServerTool({
          name: "world_ops",
          arguments: {
            op: "delete_society_world",
            instance_id: w.instance_id,
            reason: "在虚拟社会总控台主动注销世界实例",
            ui_initiated: true,
          },
        })
      );
      ui.deletingId = "";
      if (res.error) {
        state._societyError = res.error.message || "删除世界实例失败";
        state._societyNotice = "";
        ui.lastCreated = null;
      } else {
        const d = res.data || {};
        ui.confirmDeleteId = "";
        if (d.society) state.societyOverview = d.society;
        if (Array.isArray(d.sessions)) {
          state.sessions = d.sessions;
          const activeGone =
            state.activeSessionId && !d.sessions.some((s) => s && s.session_id === state.activeSessionId);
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
      state._societyError = (err && err.message) || "删除世界实例失败";
      state._societyNotice = "";
      ui.lastCreated = null;
    }
    render();
  };

  return { ensureUi, loadSociety, loadRegistry, instantiateWorld, openWorld, deleteWorld };
}

function renderWorldCard(
  el,
  w,
  { icon, openLabel, onOpen, onOpenPublic, onOpenChat, onRequestDelete, onConfirmDelete, onCancelDelete, isConfirmingDelete = false, isDeleting = false }
) {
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
  if (w.instance_id) metaParts.push(`编号：${w.instance_id}`);
  if (w.ontology_name) metaParts.push(`本体：${w.ontology_name}`);
  if (metaParts.length > 0) {
    card.appendChild(el("div", "oo-kv oo-soc-card-meta", metaParts.join(" · ")));
  }

  const rolesList = Array.isArray(w.roles) ? w.roles : [];
  if (rolesList.length > 0) {
    const roleLabels = rolesList.map((r) => (r && (r.label || r.name)) || "").filter(Boolean);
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
    card.appendChild(
      el("div", "oo-soc-warn", `⚠ 尚有未接外部接口：${w.unbound_requires.join("、")}`)
    );
  }

  const acts = el("div", "oo-actions oo-actions-inline");
  const btn = el("button", "oo-btn oo-btn-primary", openLabel || "进入工作台 →");
  btn.type = "button";
  btn.setAttribute("data-oo-open-world", w.instance_id || w.world_uri || "");
  btn.addEventListener("click", () => onOpen && onOpen(w));
  acts.appendChild(btn);
  if (typeof onOpenChat === "function" && Array.isArray(w.public_roles) && w.public_roles.length > 0) {
    const firstPr = w.public_roles[0];
    const chatBtn = el("button", "oo-btn", "💬 联系柜台");
    chatBtn.type = "button";
    chatBtn.setAttribute("data-oo-chat-world", w.instance_id || w.world_uri || "");
    chatBtn.addEventListener("click", () => onOpenChat(w, firstPr));
    acts.appendChild(chatBtn);
  }
  if (typeof onOpenPublic === "function" && Array.isArray(w.public_services) && w.public_services.length > 0) {
    const pubBtn = el("button", "oo-btn", "🧾 自助服务");
    pubBtn.type = "button";
    pubBtn.setAttribute("data-oo-public-world", w.instance_id || w.world_uri || "");
    pubBtn.addEventListener("click", () => onOpenPublic(w));
    acts.appendChild(pubBtn);
  }
  if (typeof onRequestDelete === "function" && w.instance_id) {
    const delBtn = el("button", "oo-btn oo-btn-subtle oo-btn-danger-subtle", "🗑 删除");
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
    cBox.appendChild(
      el(
        "div",
        "oo-soc-delete-msg",
        `⚠ 确认永久删除「${w.display_name || w.instance_id}」（${w.instance_id}）？将自动吊销该世界的全部跨世界绑定并清空其独立账本，不影响社会中其他世界。`
      )
    );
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
      if (onConfirmDelete) onConfirmDelete(w);
    });
    cActs.append(cancelBtn, okBtn);
    cBox.appendChild(cActs);
    card.appendChild(cBox);
  }
  return card;
}

export function renderSocietyPanel(el, state, cbs, { onClose } = {}) {
  const ui = cbs.ensureUi();
  const soc = state.societyOverview || {
    name: "默认虚拟社会",
    individual_hosts: [],
    individuals: [],
    enterprises: [],
    institutions: [],
    bindings: [],
    revocations: [],
    counts: { individuals: 0, individual_hosts: 0, enterprises: 0, institutions: 0, active_bindings: 0 },
  };
  const counts = soc.counts || {};

  const wrap = el("div", "oo-card-wrap oo-soc-wrap");
  wrap.setAttribute("data-oo-society-panel", "1");

  // Header
  const head = el("div", "oo-head");
  head.appendChild(el("span", "oo-badge oo-badge-federated", "🌐 虚拟社会"));
  head.appendChild(el("span", "oo-title", `${soc.name || "默认虚拟社会"} · 社会总控台`));
  const refBtn = el("button", "oo-btn", "↻ 刷新");
  refBtn.type = "button";
  refBtn.addEventListener("click", () => {
    state._societyError = "";
    state._societyNotice = "";
    cbs.loadSociety();
    if (ui.tab === "instantiate") cbs.loadRegistry();
  });
  head.appendChild(refBtn);
  if (state.currentCard && typeof onClose === "function" && (!Array.isArray(state.sessions) || state.sessions.length === 0 || state.hideSessionBar)) {
    const backBtn = el("button", "oo-btn", "返回当前工作台");
    backBtn.type = "button";
    backBtn.addEventListener("click", () => onClose());
    head.appendChild(backBtn);
  }
  wrap.appendChild(head);

  // Summary KPI bar
  const sub = el("div", "oo-subbar oo-soc-stats");
  sub.appendChild(el("span", "oo-pill", `👤 自然人主体 ${counts.individuals || 0}`));
  sub.appendChild(el("span", "oo-pill", `🏢 法人与企业 ${counts.enterprises || 0}`));
  sub.appendChild(el("span", "oo-pill", `🏛 制度机构 ${counts.institutions || 0}`));
  sub.appendChild(el("span", "oo-pill oo-pill-info", `🔗 生效跨世界绑定 ${counts.active_bindings || 0}`));
  wrap.appendChild(sub);

  // Society-level Macro KPI Strip (derived solely from manifest & federation relay metadata)
  const macroKpis = Array.isArray(soc.macro_kpis) ? soc.macro_kpis : [];
  if (macroKpis.length > 0) {
    const strip = el("div", "oo-wb-kpi-strip oo-soc-macro-strip");
    strip.setAttribute("data-oo-society-macro-kpis", "1");
    for (const k of macroKpis) {
      const isAlert = Boolean(k && k.alert);
      const kCard = el(
        "div",
        "oo-wb-kpi-card oo-wb-kpi-static oo-soc-kpi-card" + (isAlert ? " oo-soc-kpi-alert" : ""),
        ""
      );
      kCard.setAttribute("data-oo-society-kpi", k.label || "");
      kCard.appendChild(el("div", "oo-wb-kpi-label", k.label || ""));
      kCard.appendChild(
        el("div", "oo-wb-kpi-val" + (isAlert ? " oo-soc-kpi-val-alert" : ""), k.formatted_value || k.value || "0")
      );
      if (k.subtitle) kCard.appendChild(el("div", "oo-wb-kpi-sub", k.subtitle));
      strip.appendChild(kCard);
    }
    wrap.appendChild(strip);
  }

  // Tabs
  const tabBar = el("div", "oo-soc-tabs");
  const tabs = [
    { key: "directory", label: "🏛 已注册主体名录" },
    { key: "instantiate", label: "➕ 从本体论注册表实例化" },
    { key: "audit", label: "🔗 全社会绑定与撤权审计" },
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
      if (typeof cbs.onLocalRender === "function") cbs.onLocalRender();
    },
    onCancelDelete: () => {
      ui.confirmDeleteId = "";
      if (typeof cbs.onLocalRender === "function") cbs.onLocalRender();
    },
    onConfirmDelete: (target) => cbs.deleteWorld(target),
    isConfirmingDelete: Boolean(w.instance_id && ui.confirmDeleteId === w.instance_id),
    isDeleting: Boolean(w.instance_id && ui.deletingId === w.instance_id),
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
      emptyBox.appendChild(
        el(
          "div",
          "",
          "所有自然人、法人企业与公共机构均需注册到本虚拟社会后才可开展跨世界聘任、发薪与协同。请点击下方按钮，从本体论注册表勾选 1 个或多个本体论立即实例化。"
        )
      );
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
      // 1. Natural persons & registries
      body.appendChild(el("div", "oo-sec-title", `👤 自然人主体与登记台（${individuals.length} 名自然人 · ${indHosts.length} 个登记台）`));
      const indGrid = el("div", "oo-soc-grid");
      for (const host of indHosts) {
        indGrid.appendChild(
          renderWorldCard(el, host, {
            icon: "🪪",
            openLabel: "进入自然人登记台 →",
            onOpen: (w) => cbs.openWorld({ instance_id: w.instance_id, world_uri: w.world_uri }),
            ...deleteCardProps(host),
          })
        );
      }
      for (const p of individuals) {
        const card = el("div", "oo-soc-item");
        card.setAttribute("data-oo-society-person", p.instance_id || p.world_uri || "");
        const top = el("div", "oo-soc-item-top");
        top.appendChild(el("span", "oo-soc-item-name", `👤 ${p.display_name || p.instance_id}`));
        const stInfo = STATUS_ZH[p.status] || { text: p.status || "正常", cls: "oo-pill" };
        top.appendChild(el("span", stInfo.cls, stInfo.text));
        if (p.active_bindings_count > 0) {
          top.appendChild(el("span", "oo-pill oo-pill-info", `在岗绑定 ${p.active_bindings_count}`));
        }
        card.appendChild(top);
        const prof = p.profile || {};
        const pMeta = [];
        if (prof.person_id) pMeta.push(`编号：${prof.person_id}`);
        if (prof.skill_tier) pMeta.push(`技能：${SKILL_ZH[prof.skill_tier] || prof.skill_tier}`);
        if (pMeta.length > 0) card.appendChild(el("div", "oo-kv", pMeta.join(" · ")));
        const acts = el("div", "oo-actions oo-actions-inline");
        const enterBtn = el("button", "oo-btn oo-btn-primary", "以本人视角进入 →");
        enterBtn.type = "button";
        enterBtn.setAttribute("data-oo-open-person", p.instance_id || p.world_uri || "");
        enterBtn.addEventListener("click", () =>
          cbs.openWorld({
            world_uri: p.world_uri,
            role: p.subject_role || "",
            actor_id: p.subject_actor_id || "",
          })
        );
        acts.appendChild(enterBtn);
        if (typeof cbs.onOpenCounterChat === "function" && Array.isArray(p.public_roles) && p.public_roles.length > 0) {
          const pr = p.public_roles[0];
          const chatBtn = el("button", "oo-btn", "💬 发私聊");
          chatBtn.type = "button";
          chatBtn.setAttribute("data-oo-chat-person", p.instance_id || p.world_uri || "");
          chatBtn.addEventListener("click", () =>
            cbs.onOpenCounterChat({
              world_uri: p.world_uri,
              target_display_name: p.display_name || p.instance_id,
              public_role: pr.name,
              public_role_label: pr.label || pr.name,
              is_private_chat: true,
            })
          );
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

      // 2. Enterprises
      body.appendChild(el("div", "oo-sec-title", `🏢 法人与企业主体（${enterprises.length}）`));
      if (enterprises.length === 0) {
        body.appendChild(el("div", "oo-kv", "暂无已注册企业主体，可前往本体论注册表实例化一个或多个门店/公司世界。"));
      } else {
        const entGrid = el("div", "oo-soc-grid");
        for (const e of enterprises) {
          entGrid.appendChild(
            renderWorldCard(el, e, {
              icon: "🏢",
              openLabel: "进入工作台 →",
              onOpen: (w) => cbs.openWorld({ instance_id: w.instance_id, world_uri: w.world_uri }),
              onOpenPublic: (w) => cbs.openWorld({ instance_id: w.instance_id, world_uri: w.world_uri, surface: "public" }),
              onOpenChat: typeof cbs.onOpenCounterChat === "function"
                ? (w, pr) =>
                    cbs.onOpenCounterChat({
                      instance_id: w.instance_id,
                      world_uri: w.world_uri,
                      target_display_name: w.display_name || w.ontology_name || w.instance_id,
                      public_role: pr.name,
                      public_role_label: pr.label || pr.name,
                      is_private_chat: false,
                    })
                : null,
              ...deleteCardProps(e),
            })
          );
        }
        body.appendChild(entGrid);
      }

      // 3. Institutions
      if (institutions.length > 0) {
        body.appendChild(el("div", "oo-sec-title", `🏛 公共与制度机构（${institutions.length}）`));
        const instGrid = el("div", "oo-soc-grid");
        for (const ins of institutions) {
          instGrid.appendChild(
            renderWorldCard(el, ins, {
              icon: "🏛",
              openLabel: "进入机构工作台 →",
              onOpen: (w) => cbs.openWorld({ instance_id: w.instance_id, world_uri: w.world_uri }),
              onOpenPublic: (w) => cbs.openWorld({ instance_id: w.instance_id, world_uri: w.world_uri, surface: "public" }),
              onOpenChat: typeof cbs.onOpenCounterChat === "function"
                ? (w, pr) =>
                    cbs.onOpenCounterChat({
                      instance_id: w.instance_id,
                      world_uri: w.world_uri,
                      target_display_name: w.display_name || w.ontology_name || w.instance_id,
                      public_role: pr.name,
                      public_role_label: pr.label || pr.name,
                      is_private_chat: false,
                    })
                : null,
              ...deleteCardProps(ins),
            })
          );
        }
        body.appendChild(instGrid);
      }

      // 4. Inter-World Natural Language Negotiation Transcripts (when present)
      const negSec = renderNegotiationThreadsSection(
        el,
        soc.negotiation_threads,
        typeof cbs.onOpenCounterChat === "function"
          ? (t) =>
              cbs.onOpenCounterChat({
                world_uri: t.target_world_uri,
                target_display_name: t.target_display_name || t.target_world_uri,
                public_role: t.public_role,
                public_role_label: t.public_role_label || t.public_role,
                caller_world_uri: t.caller_world_uri,
                caller_display_name: t.caller_display_name || t.caller_world_uri,
                thread_id: t.thread_id,
                is_private_chat: false,
              })
          : null
      );
      if (negSec) body.appendChild(negSec);

      // 5. Cross-world Clearing & Collaboration Flows
      body.appendChild(renderClearingFlowsSection(el, soc.clearing_flows));
    }
  } else if (ui.tab === "instantiate") {
    if (!state._societyError && !state._societyNotice && ui.lastCreated) {
      const okBox = el("div", "oo-status-banner oo-status-ok");
      okBox.appendChild(
        el(
          "span",
          "",
          `✓ 已在虚拟社会中成功实例化「${ui.lastCreated.display_name}」（编号：${ui.lastCreated.instance_id}）`
        )
      );
      const goBtn = el("button", "oo-btn oo-btn-primary", "立即进入该世界工作台 →");
      goBtn.type = "button";
      goBtn.setAttribute("data-oo-enter-created", ui.lastCreated.instance_id || "");
      const createdRef = ui.lastCreated;
      goBtn.addEventListener("click", () =>
        cbs.openWorld({ instance_id: createdRef.instance_id, world_uri: createdRef.world_uri })
      );
      okBox.appendChild(goBtn);
      body.appendChild(okBox);
    }

    // Search + category filter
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
      if (ev.key === "Enter") cbs.loadRegistry();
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
      body.appendChild(
        el(
          "div",
          "oo-sec-title",
          `步骤 1：勾选 1 个或多个本体论蓝图（共找到 ${entries.length} 个，多选将自动组合校验）`
        )
      );
      const listEl = el("div", "oo-soc-reg-list");
      for (const entry of entries) {
        if (entry && entry.ontology_id) {
          const entryLbl = entry.label || entry.name || entry.ontology_id;
          if (entryLbl) ui.selectedLabels[entry.ontology_id] = entryLbl;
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
            if (!ui.selectedIds.includes(entry.ontology_id)) ui.selectedIds.push(entry.ontology_id);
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
        topLine.appendChild(
          el("span", "oo-pill", `${SOURCE_LABELS[entry.source] || entry.source}${entry.layer && entry.source === "stdlib" ? ` · ${entry.layer}` : ""}`)
        );
        topLine.appendChild(
          el(
            "span",
            entry.has_runtime ? "oo-pill oo-pill-ok" : "oo-pill oo-pill-info",
            entry.has_runtime ? "含预置运行态" : "纯蓝图·自动装配"
          )
        );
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

      // Step 2: Instance name & id form
      body.appendChild(el("div", "oo-sec-title", "步骤 2：填写新世界实例名称与编号并注册"));
      const labelById = new Map(entries.map((e) => [e.ontology_id, e.label || e.name || e.ontology_id]));
      const selLabels = ui.selectedIds.map((id) => ui.selectedLabels[id] || labelById.get(id) || id);
      const selBar = el("div", "oo-kv oo-soc-sel-bar");
      selBar.setAttribute("data-oo-selected-summary", "1");
      const selSummary =
        ui.selectedIds.length === 0
          ? "尚未勾选本体论（请在上方勾选 1 个或多个）"
          : `已选 ${ui.selectedIds.length} 个本体论：${selLabels.join(" + ")}${ui.selectedIds.length > 1 ? "（将执行多本体组合冲突校验）" : ""}`;
      selBar.appendChild(el("div", "oo-soc-sel-text", selSummary));
      if (ui.selectedIds.length > 0) {
        const chipsWrap = el("div", "oo-soc-sel-chips");
        ui.selectedIds.forEach((id, idx) => {
          const disp = selLabels[idx];
          const chip = el("span", "oo-pill oo-pill-info oo-soc-sel-chip");
          chip.setAttribute("data-oo-selected-chip", id);
          if (disp !== id) chip.title = id;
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
        ["institution", "公共与制度机构"],
      ]) {
        const opt = el("option", "", lbl);
        opt.value = val;
        if (ui.targetCategory === val) opt.selected = true;
        catSel.appendChild(opt);
      }
      catSel.addEventListener("change", () => {
        ui.targetCategory = catSel.value;
      });
      catWrap.appendChild(catSel);

      formGrid.append(nameWrap, idWrap, catWrap);
      body.appendChild(formGrid);

      const submitBar = el("div", "oo-actions");
      const subBtn = el(
        "button",
        "oo-btn oo-btn-primary",
        state._societySubmitting ? "正在校验并实例化..." : "🚀 实例化并注册到虚拟社会"
      );
      subBtn.type = "button";
      subBtn.disabled = Boolean(state._societySubmitting) || ui.selectedIds.length === 0;
      subBtn.setAttribute("data-oo-inst-submit", "1");
      subBtn.addEventListener("click", () => {
        if (state._societySubmitting) return;
        subBtn.disabled = true;
        cbs.instantiateWorld();
      });
      submitBar.appendChild(subBtn);
      body.appendChild(submitBar);
    }
  } else {
    // Tab 3: Cross-world bindings & CRL audit
    const bindings = Array.isArray(soc.bindings) ? soc.bindings : [];
    const revocations = Array.isArray(soc.revocations) ? soc.revocations : [];
    body.appendChild(el("div", "oo-sec-title", `🔗 全社会跨世界槽位绑定（${bindings.length}）`));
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
        if (b.contract_ref) parts.push(`契约单号：${b.contract_ref}`);
        if (b.revoked_reason) parts.push(`解除原因：${b.revoked_reason}`);
        const detailEl = el("div", "oo-kv", parts.join(" · "));
        if (b.slot_name && slotDisp !== b.slot_name) detailEl.title = `slot: ${b.slot_name}`;
        info.appendChild(detailEl);
        row.appendChild(info);
        body.appendChild(row);
      }
    }

    body.appendChild(el("div", "oo-sec-title", `🛑 权威吊销记录 CRL（${revocations.length}）`));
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
        const revokerDisp = r.revoked_by
          ? formatWorldRef(r.revoked_by_display_name, r.revoked_by)
          : "-";
        const revTime = formatFlowTime(r.revoked_at) || "-";
        const metaEl = el(
          "div",
          "oo-kv",
          `发起方：${revokerDisp} · 原因：${r.reason || "-"} · 时间：${revTime}`
        );
        if (r.revoked_by && revokerDisp !== r.revoked_by) metaEl.title = r.revoked_by;
        info.appendChild(metaEl);
        row.appendChild(info);
        body.appendChild(row);
      }
    }
    const negAuditSec = renderNegotiationThreadsSection(
      el,
      soc.negotiation_threads,
      typeof cbs.onOpenCounterChat === "function"
        ? (t) =>
            cbs.onOpenCounterChat({
              world_uri: t.target_world_uri,
              target_display_name: t.target_display_name || t.target_world_uri,
              public_role: t.public_role,
              public_role_label: t.public_role_label || t.public_role,
              caller_world_uri: t.caller_world_uri,
              caller_display_name: t.caller_display_name || t.caller_world_uri,
              thread_id: t.thread_id,
              is_private_chat: false,
            })
        : null
    );
    if (negAuditSec) body.appendChild(negAuditSec);
    body.appendChild(renderClearingFlowsSection(el, soc.clearing_flows));
  }

  function renderNow() {
    if (typeof cbs.onLocalRender === "function") cbs.onLocalRender();
  }

  wrap.appendChild(body);
  return wrap;
}
