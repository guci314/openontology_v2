/**
 * Conversational Counter & Natural-Person Private Chat UI (RFC-0012).
 *
 * 100% Domain-Agnostic M2 UI (ZERO industry/entity hardcoding).
 * Works cleanly in both Antigravity MCP Apps iframe and DSH 360px/440px narrow panes:
 *   1. Visitor / Friend Counter Chat Panel (`Provides: AgentInterface` / `public Role`)
 *      with prominent Context Isolation Header (`当前对话上下文：<目标世界> · <对外岗位>`).
 *   2. Internal Role Staff Reception Queue Drawer (AI ⇄ Human live mode switch + thread replies).
 */

const MODE_META = {
  ai: { badge: "🤖 AI 接待", cls: "oo-pill oo-pill-info" },
  human: { badge: "👤 人工接管", cls: "oo-pill oo-pill-warn" },
};

const THREAD_STATUS_ZH = {
  OPEN: { text: "进行中", cls: "oo-pill oo-pill-info" },
  WAITING_STAFF: { text: "待人工回复", cls: "oo-pill oo-pill-warn" },
  AGREED: { text: "已达成", cls: "oo-pill oo-pill-ok" },
  COMPLETED: { text: "已达成", cls: "oo-pill oo-pill-ok" },
  REJECTED: { text: "已终止", cls: "oo-pill oo-pill-err" },
  CLOSED: { text: "已完结", cls: "oo-pill" },
};

export function createCounterChatCallbacks({ state, bridge, extractToolPayload, render }) {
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
        draft: "",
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
        replyDrafts: {},
      };
    }
    return state._staffQueue;
  };

  const buildCallerRouteArgs = (chat) => {
    const args = { ui_initiated: true };
    if (chat.worldUri) args.world_uri = chat.worldUri;
    else if (chat.instanceId) args.instance_id = chat.instanceId;
    else if (chat.sessionId) args.session_id = chat.sessionId;
    else if (state.activeSessionId) args.session_id = state.activeSessionId;
    if (chat.publicRole) args.public_role = chat.publicRole;
    if (chat.callerWorldUri) args.caller_world_uri = chat.callerWorldUri;
    if (chat.callerDisplayName) args.caller_display_name = chat.callerDisplayName;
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
    is_private_chat = false,
  } = {}) => {
    if (!bridge || typeof bridge.callServerTool !== "function") return;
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
            if (ld.target_display_name) chat.targetDisplayName = ld.target_display_name;
            if (match.public_role) chat.publicRole = match.public_role;
            if (match.public_role_label) chat.publicRoleLabel = match.public_role_label;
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
          if (d.target_display_name) chat.targetDisplayName = d.target_display_name;
          if (chat.thread && chat.thread.public_role) chat.publicRole = chat.thread.public_role;
          if (chat.thread && chat.thread.public_role_label) chat.publicRoleLabel = chat.thread.public_role_label;
        }
      }
      chat.loading = false;
    } catch (err) {
      chat.loading = false;
      chat.error = (err && err.message) || "无法开启对话会话";
    }
    render();
  };

  const sendCounterMessage = async (rawText) => {
    if (!bridge || typeof bridge.callServerTool !== "function") return;
    const chat = ensureChat();
    if (chat.sending || chat.loading) return;
    const text = String(rawText !== undefined ? rawText : chat.draft || "").trim();
    if (!text) return;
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
        message: text,
      };
      const res = extractToolPayload(await bridge.callServerTool({ name: "world_ops", arguments: args }));
      chat.sending = false;
      if (res.error) {
        chat.error = res.error.message || "消息发送失败";
        chat.draft = text;
      } else {
        const d = res.data || {};
        if (d.thread) chat.thread = d.thread;
        if (Array.isArray(d.turns)) chat.turns = d.turns;
      }
    } catch (err) {
      chat.sending = false;
      chat.error = (err && err.message) || "消息发送失败";
      chat.draft = text;
    }
    render();
  };

  const refreshCounterThread = async () => {
    if (!bridge || typeof bridge.callServerTool !== "function") return;
    const chat = ensureChat();
    if (!chat.thread || !chat.thread.thread_id) return;
    chat.loading = true;
    chat.error = "";
    render();
    try {
      const args = {
        ...buildCallerRouteArgs(chat),
        op: "counter_list_threads",
        thread_id: chat.thread.thread_id,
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
      chat.error = (err && err.message) || "无法刷新对话记录";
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
    if (!state.activeSessionId || !bridge || typeof bridge.callServerTool !== "function") return;
    const q = ensureQueue();
    q.loading = true;
    q.error = "";
    render();
    try {
      const res = extractToolPayload(
        await bridge.callServerTool({
          name: "world_ops",
          arguments: { session_id: state.activeSessionId, op: "counter_list_threads", ui_initiated: true },
        })
      );
      q.loading = false;
      if (res.error) {
        q.error = res.error.message || "无法读取对外接待队列";
      } else {
        const d = res.data || {};
        q.managedRoles = Array.isArray(d.managed_public_roles) ? d.managed_public_roles : [];
        q.threads = Array.isArray(d.threads) ? d.threads : [];
        if (
          !q.selectedThreadId ||
          !q.threads.some((t) => t.thread_id === q.selectedThreadId)
        ) {
          const waiting = q.threads.find((t) => t.status === "WAITING_STAFF");
          q.selectedThreadId = waiting ? waiting.thread_id : q.threads[0] ? q.threads[0].thread_id : "";
        }
      }
    } catch (err) {
      q.loading = false;
      q.error = (err && err.message) || "无法读取对外接待队列";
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
    if (!state.activeSessionId || !bridge || typeof bridge.callServerTool !== "function") return;
    const q = ensureQueue();
    if (q.togglingMode) return;
    q.togglingMode = true;
    q.error = "";
    q.loading = true;
    render();
    try {
      const res = extractToolPayload(
        await bridge.callServerTool({
          name: "world_ops",
          arguments: {
            session_id: state.activeSessionId,
            op: "counter_set_mode",
            public_role: publicRole,
            handler_mode: handlerMode,
            ui_initiated: true,
          },
        })
      );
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
      q.error = (err && err.message) || "切换接待模式未通过";
      render();
    }
  };

  const replyAsStaff = async (threadId, rawText) => {
    if (!state.activeSessionId || !bridge || typeof bridge.callServerTool !== "function") return;
    const q = ensureQueue();
    if (q.sending) return;
    const text = String(rawText !== undefined ? rawText : q.replyDrafts[threadId] || "").trim();
    if (!text) return;
    q.sending = true;
    q.error = "";
    q.replyDrafts[threadId] = "";
    render();
    try {
      const res = extractToolPayload(
        await bridge.callServerTool({
          name: "world_ops",
          arguments: {
            session_id: state.activeSessionId,
            op: "counter_reply",
            thread_id: threadId,
            message: text,
            ui_initiated: true,
          },
        })
      );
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
      q.error = (err && err.message) || "回复消息未通过";
      q.replyDrafts[threadId] = text;
      render();
    }
  };

  const toggleCounterChatMode = async () => {
    if (!bridge || typeof bridge.callServerTool !== "function") return;
    const chat = ensureChat();
    if (chat.togglingMode || chat.loading) return;
    const th = chat.thread || {};
    const pr = chat.publicRole || th.public_role || "";
    if (!pr) return;
    const nextMode = (th.handler_mode || "human") === "ai" ? "human" : "ai";
    chat.togglingMode = true;
    chat.error = "";
    render();
    try {
      const args = {
        ui_initiated: true,
        op: "counter_set_mode",
        public_role: pr,
        handler_mode: nextMode,
      };
      if (chat.worldUri) args.world_uri = chat.worldUri;
      else if (chat.instanceId) args.instance_id = chat.instanceId;
      else if (chat.sessionId) args.session_id = chat.sessionId;
      else if (state.activeSessionId) args.session_id = state.activeSessionId;
      if (th.thread_id) args.thread_id = th.thread_id;
      const res = extractToolPayload(await bridge.callServerTool({ name: "world_ops", arguments: args }));
      chat.togglingMode = false;
      if (res.error) {
        chat.error = res.error.message || "切换接待模式未通过";
      } else {
        const d = res.data || {};
        if (d.thread) chat.thread = d.thread;
        else if (chat.thread) chat.thread = { ...chat.thread, handler_mode: d.handler_mode || nextMode };
        if (Array.isArray(d.turns)) chat.turns = d.turns;
      }
    } catch (err) {
      chat.togglingMode = false;
      chat.error = (err && err.message) || "切换接待模式未通过";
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
    replyAsStaff,
  };
}

function scrollLogToBottom(log) {
  if (!log) return;
  const apply = () => {
    try {
      if (typeof log.scrollHeight === "number") log.scrollTop = log.scrollHeight;
    } catch {
      // Ignore headless DOM environments without layout metrics
    }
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
  if (s.startsWith("|")) s = s.slice(1);
  if (s.endsWith("|")) s = s.slice(0, -1);
  return s.split("|").map((c) => c.trim());
}

function isMdTableSep(line) {
  const s = String(line || "").trim();
  return /^\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?$/.test(s);
}

function renderSafeChatMarkdown(el, bubble, rawText) {
  const text = String(rawText ?? "");
  if (!text) return;
  const lines = text.replace(/\r\n/g, "\n").split("\n");
  let i = 0;
  while (i < lines.length) {
    const cur = lines[i];
    if (
      cur.includes("|") &&
      i + 1 < lines.length &&
      isMdTableSep(lines[i + 1]) &&
      splitMdTableRow(cur).length >= 2
    ) {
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
        for (let ci = 0; ci < headers.length; ci += 1) {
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
    log.appendChild(
      el("div", "oo-chat-empty", "对话已建立，请在下方直接用自然语言说明您的需求。")
    );
    return log;
  }
  for (const t of turns) {
    const side = t.sender_side || "system";
    const alignCls =
      side === "system"
        ? "oo-chat-system"
        : perspective === "staff"
          ? side === "counter"
            ? "oo-chat-self"
            : "oo-chat-other"
          : side === "caller"
            ? "oo-chat-self"
            : "oo-chat-other";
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
          const kvParts = Object.entries(r.details)
            .slice(0, 6)
            .map(([k, v]) => {
              if (v && typeof v === "object" && typeof v.attachment_id === "string" && typeof v.filename === "string") {
                return `${k}：📎 ${v.filename}`;
              }
              return `${k}：${typeof v === "object" ? JSON.stringify(v) : String(v)}`;
            });
          if (kvParts.length > 0) rc.appendChild(el("div", "oo-kv", kvParts.join(" · ")));
        }
        row.appendChild(rc);
      }
    }
    log.appendChild(row);
  }
  scrollLogToBottom(log);
  return log;
}

export function renderCounterChatPanel(el, state, cbs) {
  const chat = cbs.ensureChat();
  const th = chat.thread || {};
  const mode = th.handler_mode || "human";
  const mInfo = MODE_META[mode] || MODE_META.human;
  const stKey = String(th.status || "").toUpperCase();
  const stInfo = stKey ? THREAD_STATUS_ZH[stKey] || { text: th.status, cls: "oo-pill" } : null;
  const isStandalonePublicVisitor = Boolean(
    state.currentCard && state.currentCard.actor && state.currentCard.actor.role === "__public__"
  );
  const canToggleMode = Boolean(
    state.switcherMode !== "production" &&
      !isStandalonePublicVisitor &&
      (chat.publicRole || th.public_role) &&
      typeof cbs.toggleCounterChatMode === "function"
  );

  const wrap = el("div", "oo-card-wrap oo-chat-wrap");
  wrap.setAttribute("data-oo-counter-chat", "1");
  if (th.target_world_uri || chat.worldUri) {
    wrap.setAttribute("data-oo-counter-context", th.target_world_uri || chat.worldUri);
  }

  const head = el("div", "oo-head oo-chat-head");
  head.appendChild(
    el("span", "oo-badge oo-badge-federated", chat.isPrivateChat ? "💬 自然人私聊" : "💬 对外柜台")
  );
  head.appendChild(
    el("span", "oo-title", `当前对话上下文：${chat.targetDisplayName} · ${chat.publicRoleLabel}`)
  );
  if (canToggleMode) {
    const nextMode = mode === "ai" ? "human" : "ai";
    const modeBtn = el(
      "button",
      "oo-btn oo-btn-sm" + (mode === "ai" ? "" : " oo-btn-primary"),
      chat.togglingMode ? "切换中..." : mode === "ai" ? "👤 切换人工接管" : "🤖 切回 AI 值守"
    );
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
  if (stInfo) sub.appendChild(el("span", stInfo.cls, stInfo.text));
  if (th.thread_id) {
    const tidTag = el("span", "oo-thread-id-tag", th.thread_id);
    tidTag.setAttribute("data-oo-chat-thread-id", th.thread_id);
    sub.appendChild(tidTag);
  }
  sub.appendChild(
    el(
      "span",
      "oo-kv",
      chat.isPrivateChat
        ? `🔒 独立私聊上下文：仅限「${chat.targetDisplayName}」个人视角`
        : `🔒 独立柜台上下文：仅限「${chat.targetDisplayName}」对外业务`
    )
  );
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
  inp.placeholder = chat.isPrivateChat
    ? `向「${chat.targetDisplayName}」发私聊消息...`
    : `向「${chat.targetDisplayName} · ${chat.publicRoleLabel}」发送消息...`;
  inp.value = chat.draft || "";
  inp.disabled = Boolean(chat.loading || chat.sending || th.status === "CLOSED");
  inp.setAttribute("data-oo-counter-input", "1");
  inp.addEventListener("input", () => {
    chat.draft = inp.value;
  });
  inp.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" && !ev.shiftKey && !ev.isComposing && !ev.repeat) {
      ev.preventDefault();
      if (chat.sending || chat.loading) return;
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
    if (chat.sending || chat.loading) return;
    sendBtn.disabled = true;
    inp.disabled = true;
    cbs.sendCounterMessage(inp.value);
  });
  compose.append(inp, sendBtn);
  body.appendChild(compose);
  wrap.appendChild(body);
  return wrap;
}

export function renderPublicRoleCounterSection(el, role, sid, counterCbs) {
  const pubRoles = Array.isArray(role && role.public_roles) ? role.public_roles : [];
  if (pubRoles.length === 0) return null;
  const box = el("div", "oo-chat-portal-bar");
  box.appendChild(el("div", "oo-sec-title", "💬 对外对话柜台（自然语言交互）"));
  const acts = el("div", "oo-actions oo-actions-inline");
  for (const pr of pubRoles) {
    const modeLabel = pr.handler_mode === "ai" ? "AI 接待" : "人工接待";
    const btn = el("button", "oo-btn oo-btn-primary", `💬 联系「${pr.label || pr.name}」（${modeLabel}）`);
    btn.type = "button";
    btn.setAttribute("data-oo-portal-chat", pr.name || "");
    btn.addEventListener("click", () =>
      counterCbs.openCounterChat({
        session_id: sid,
        target_display_name: role.world_display_name || role.name || "对外柜台",
        public_role: pr.name,
        public_role_label: pr.label || pr.name,
      })
    );
    acts.appendChild(btn);
  }
  box.appendChild(acts);
  return box;
}

export function renderStaffReceptionDrawer(el, state, cbs) {
  const q = cbs.ensureQueue();
  const wrap = el("div", "oo-card-wrap oo-staff-queue-wrap");
  wrap.setAttribute("data-oo-staff-queue", "1");

  const head = el("div", "oo-head");
  head.appendChild(el("span", "oo-badge oo-badge-role", "💬 接待队列"));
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
  if (q.loading) body.appendChild(el("div", "oo-status-banner", "正在加载对外接待会话..."));
  if (q.error) body.appendChild(el("div", "oo-status-banner oo-status-err", `⚠ ${q.error}`));

  // Mode toggles for each managed public role
  if (q.managedRoles.length > 0) {
    const modeRow = el("div", "oo-staff-modes");
    for (const mr of q.managedRoles) {
      const isAi = mr.handler_mode === "ai";
      const pill = el("div", "oo-staff-mode-item");
      pill.appendChild(el("strong", "", `${mr.label || mr.name}`));
      pill.appendChild(el("span", isAi ? "oo-pill oo-pill-info" : "oo-pill oo-pill-warn", isAi ? "🤖 AI 自动接待" : "👤 人工接待"));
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
      top.appendChild(el("span", "oo-soc-item-name", `👤 ${th.caller_display_name || th.caller_world_uri}`));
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
            if (q.sending) return;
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
          if (q.sending) return;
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
