/**
 * Compact 1-Line Identity Switcher + Popover for OpenOntology M0 4-Card Workbench.
 *
 * Supports two strict modes:
 *  - "production": Real employee view — shows ONLY the current user's own authorized sessions/roles
 *    (zero company-wide directory; collapses to a plain badge when only 1 identity exists).
 *  - "directory": Demo / Sandbox / Admin Persona Switcher — lightweight grouped Role & Organ
 *    ActorDirectory with search, recent 4, >5 auto-collapse, single-query pending badges,
 *    world/ontology scoping, folded default/other views, and lazy session activation on click.
 */

const RECENT_STORAGE_KEY = "oo_m0_recent_identities_v1";
const MAX_RECENT = 4;
const AUTO_COLLAPSE_THRESHOLD = 5;

function loadRecentKeys(state) {
  if (Array.isArray(state._recentIdentities)) return state._recentIdentities;
  try {
    const raw = globalThis.localStorage && globalThis.localStorage.getItem(RECENT_STORAGE_KEY);
    if (raw) {
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed)) {
        state._recentIdentities = parsed.slice(0, 20);
        return state._recentIdentities;
      }
    }
  } catch {
    // Ignore storage unavailability
  }
  state._recentIdentities = [];
  return state._recentIdentities;
}

export function recordRecentIdentity(state, item) {
  if (!item) return;
  const key = identityKey(item);
  if (!key) return;
  const list = loadRecentKeys(state).filter((x) => x !== key);
  list.unshift(key);
  state._recentIdentities = list.slice(0, 20);
  try {
    if (globalThis.localStorage) {
      globalThis.localStorage.setItem(RECENT_STORAGE_KEY, JSON.stringify(state._recentIdentities));
    }
  } catch {
    // Ignore storage unavailability
  }
}

function canonicalRlsKey(rls) {
  if (!rls || typeof rls !== "object") return "";
  const keys = Object.keys(rls).filter((k) => rls[k] !== null && rls[k] !== undefined && String(rls[k]) !== "").sort();
  if (keys.length === 0) return "";
  return keys.map((k) => `${k}=${String(rls[k])}`).join("&");
}

export function identityKey(item) {
  if (!item) return "";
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
  if (sandboxIndexMap.size <= 1) return "沙盘演练";
  return idx ? `沙盘 #${idx}` : `沙盘 (${String(worldId).slice(-4)})`;
}

function isSyntheticDefaultActor(session) {
  const aid = String(session.actor_id || "");
  return (
    aid.startsWith("m0:") ||
    aid.startsWith("mailbox:") ||
    aid.endsWith("_01") ||
    !session.display_name ||
    session.display_name === session.role_label
  );
}

function matchesQuery(entry, q) {
  if (!q) return true;
  const needle = q.toLowerCase();
  const hay = [
    entry.display_name || "",
    entry.role_label || "",
    entry.role || "",
    entry.actor_id || "",
    entry.rls_tags ? Object.values(entry.rls_tags).join(" ") : "",
  ]
    .join(" ")
    .toLowerCase();
  return hay.includes(needle);
}

export function renderIdentitySwitcher(
  el,
  clearNode,
  state,
  { formatActorRole, onSwitchSession, onActivateIdentity, onLoadDirectory, onToggleBindings, onToggleSociety, onToggleStaffQueue, onCloseCounterChat, onToggleSop, onRefreshActive }
) {
  const sessions = Array.isArray(state.sessions) ? state.sessions : [];
  const active = sessions.find((s) => s.session_id === state.activeSessionId) || sessions[0] || null;
  const switcherMode = state.switcherMode === "production" ? "production" : "directory";
  const roster = switcherMode === "directory" && state.identityRoster ? state.identityRoster : null;

  const host = el("div", "oo-switcher-wrap");
  host.setAttribute("data-oo-switcher-mode", switcherMode);

  // When inside a counter or private chat panel, replace the underlying Role/Visitor switcher bar
  // with a dedicated Context Bar reflecting the active chat target so users never confuse contexts.
  if (state._counterChat && state._counterChat.open) {
    const chat = state._counterChat;
    const th = chat.thread || {};
    const mode = th.handler_mode || "human";
    const ctxBar = el("div", "oo-session-bar oo-switcher-bar oo-chat-topbar");
    ctxBar.setAttribute("data-oo-chat-topbar", "1");
    const targetName = chat.targetDisplayName || "对外柜台";
    const ctxLabel = chat.isPrivateChat
      ? `💬 ${targetName} · 个人私聊`
      : `💬 ${targetName} · ${chat.publicRoleLabel || "对外柜台"}`;
    ctxBar.appendChild(el("span", "oo-switcher-current", ctxLabel));
    ctxBar.appendChild(
      el(
        "span",
        mode === "ai" ? "oo-badge oo-badge-role" : "oo-badge oo-badge-sandbox",
        mode === "ai" ? "🤖 AI 接待" : "👤 人工接管"
      )
    );
    if (switcherMode === "directory" && typeof onToggleSociety === "function") {
      const socBtn = el("button", "oo-btn oo-switcher-society-btn", "🌐 虚拟社会");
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

  // Build sandbox world numbering for current ontology
  const activeOnto = (active && active.ontology) || (roster && roster.ontology) || "";
  const activeWorldId = (active && active.world_id) || (active && active.mode === "sandbox" ? "sandbox" : "live");
  const buildSandboxMap = (onto) => {
    const m = new Map();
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

  // 1-line compact trigger bar
  const bar = el("div", "oo-session-bar oo-switcher-bar");
  const curIsAgent =
    (active && active.actor_type === "agent") ||
    Boolean(state.currentCard && state.currentCard.actor && state.currentCard.actor.actor_type === "agent");
  const curIcon =
    active && active.surface === "mailbox"
      ? "📬"
      : active && active.surface === "public"
        ? "🌐"
        : active && active.role === "admin"
          ? "🛡"
          : curIsAgent
            ? "🤖"
            : "👤";
  const curRoleDisp = active ? active.role_label || formatActorRole(active.role) : "未选择岗位";
  const curWho = active && active.display_name && active.display_name !== curRoleDisp
    ? `${active.display_name} · ${curRoleDisp}`
    : curRoleDisp;
  const cachedDash = active && state._dashboardBySession ? state._dashboardBySession[active.session_id] : null;
  const worldNameChip =
    (cachedDash && cachedDash.worldDisplayName) ||
    (active && (active.instance_label || active.ontology_label)) ||
    "";
  const showWorldPrefix = Boolean(
    cachedDash &&
      worldNameChip &&
      !curWho.startsWith(worldNameChip) &&
      !(active && (active.surface === "public" || active.surface === "mailbox"))
  );
  const curWorldText = active
    ? showWorldPrefix
      ? active.mode === "sandbox"
        ? "沙盘演练"
        : "正式库"
      : worldDisplayLabel(activeWorldId, active.mode, activeSbMap, active.instance_label || active.instance_id || "")
    : "";

  const curSpan = el("span", "oo-switcher-current", showWorldPrefix ? `${curIcon} ${worldNameChip} · ${curWho}` : `${curIcon} ${curWho}`);
  bar.appendChild(curSpan);
  const curIsFederated = Boolean(
    (active && (active.is_federated || (active.external_identity && String(active.external_identity).startsWith("world://")))) ||
      (state.currentCard &&
        state.currentCard.actor &&
        state.currentCard.actor.external_identity &&
        String(state.currentCard.actor.external_identity).startsWith("world://"))
  );
  if (curIsFederated && !(active && (active.surface === "mailbox" || active.surface === "public"))) {
    bar.appendChild(el("span", "oo-badge oo-badge-federated", "🌐 联邦主体"));
  }
  if (curIsAgent && !(active && (active.surface === "mailbox" || active.surface === "public"))) {
    bar.appendChild(el("span", "oo-badge oo-badge-role", "数字员工"));
  }
  const activeSurface = (active && active.surface) || (state.currentCard && state.currentCard.card_type === "mailbox" ? "mailbox" : "role");
  if (curWorldText && !(activeSurface === "public" && (!active || active.mode !== "sandbox"))) {
    const wCls = active && active.mode === "sandbox" ? "oo-badge oo-badge-sandbox" : "oo-badge oo-badge-live";
    bar.appendChild(el("span", wCls, curWorldText));
  }

  // Append staff counter/private-chat reception queue toggle whenever this internal role manages >=1 public role (works in both directory & production modes!)
  const managedPubRoles =
    state.currentCard && state.currentCard.payload && state.currentCard.payload.role && Array.isArray(state.currentCard.payload.role.managed_public_roles)
      ? state.currentCard.payload.role.managed_public_roles
      : cachedDash && Array.isArray(cachedDash.managedPublicRoles)
        ? cachedDash.managedPublicRoles
        : [];
  if (activeSurface === "role" && managedPubRoles.length > 0 && typeof onToggleStaffQueue === "function") {
    const waitingTotal = managedPubRoles.reduce((acc, m) => acc + (Number(m.waiting_count) || 0), 0);
    const qOpen = Boolean(state._staffQueue && state._staffQueue.open);
    const qLbl = qOpen ? "收起接待" : waitingTotal > 0 ? `💬 接待队列 (${waitingTotal})` : "💬 接待队列";
    const qBtn = el("button", "oo-btn oo-switcher-queue-btn" + (waitingTotal > 0 ? " oo-btn-primary" : ""), qLbl);
    qBtn.type = "button";
    qBtn.setAttribute("data-oo-staff-queue-toggle", "1");
    qBtn.addEventListener("click", () => onToggleStaffQueue());
    bar.appendChild(qBtn);
  }

  // Append compact ? 岗位指引 & ↻ 刷新 right-aligned actions when Situation-First dashboard is active (both directory & production modes)
  const activeSops = Array.isArray(state._activeRoleSops) ? state._activeRoleSops : [];
  const activeMem = state._activeRoleMemory && typeof state._activeRoleMemory === "object" ? state._activeRoleMemory : null;
  const hasMemContent = Boolean(
    activeMem &&
      ((Array.isArray(activeMem.available_docs_index) && activeMem.available_docs_index.length > 0) ||
        (Array.isArray(activeMem.caution_cases) && activeMem.caution_cases.length > 0) ||
        (activeMem.permissions && activeMem.permissions.can_create_doc_draft))
  );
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

  // P0 Security Boundary: External Public Service Portal & External Organ Mailbox MUST NEVER expose
  // internal staff identity switcher ("切换身份 ▾") or slot bindings!
  // Only allow "🌐 虚拟社会" on public portal when explicitly entered from a live Virtual Society workspace.
  if (activeSurface === "public" || activeSurface === "mailbox") {
    if (
      activeSurface === "public" &&
      switcherMode === "directory" &&
      Boolean(state.societyOverview) &&
      typeof onToggleSociety === "function"
    ) {
      const socBtn = el("button", "oo-btn oo-switcher-society-btn", state._societyOpen ? "返回服务台" : "🌐 虚拟社会");
      socBtn.type = "button";
      socBtn.setAttribute("data-oo-society-toggle", "1");
      socBtn.addEventListener("click", () => onToggleSociety());
      bar.appendChild(socBtn);
    }
    host.appendChild(bar);
    return host;
  }

  // In strict production mode with only 1 identity, render clean read-only bar (zero switch button!)
  const canSwitch = switcherMode === "directory" || sessions.length > 1;
  if (!canSwitch) {
    host.appendChild(bar);
    return host;
  }

  const toggleBtn = el("button", "oo-btn oo-switcher-trigger", "切换身份 ▾");
  toggleBtn.type = "button";
  toggleBtn.setAttribute("data-oo-switcher-toggle", "1");
  bar.appendChild(toggleBtn);
  if (
    switcherMode === "directory" &&
    typeof onToggleBindings === "function"
  ) {
    const bindBtn = el("button", "oo-btn oo-switcher-bindings-btn", state._bindingsOpen ? "收起绑定" : "🔗 槽位绑定");
    bindBtn.type = "button";
    bindBtn.setAttribute("data-oo-bindings-toggle", "1");
    bindBtn.addEventListener("click", () => onToggleBindings());
    bar.appendChild(bindBtn);
  }
  if (
    switcherMode === "directory" &&
    typeof onToggleSociety === "function"
  ) {
    const socBtn = el("button", "oo-btn oo-switcher-society-btn", state._societyOpen ? "返回岗位" : "🌐 虚拟社会");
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

  // Local popover UI state (persisted on state across re-renders while open)
  if (!state._switcherUi) {
    state._switcherUi = {
      query: "",
      selectedOnto: activeOnto,
      selectedWorldId: activeWorldId,
      expandedGroups: new Map(),
      otherOpen: false,
      activeRowIdx: -1,
      lastActiveSessionId: state.activeSessionId || "",
    };
  }
  const ui = state._switcherUi;
  // Always realign selected ontology & world (especially sandbox world!) whenever active session changes or popover is closed
  if (
    !state._switcherOpen ||
    ui.lastActiveSessionId !== (state.activeSessionId || "") ||
    !ui.selectedOnto ||
    !sessions.some((s) => (s.ontology || "") === ui.selectedOnto)
  ) {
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
    if (!bodyHost) return;
    clearNode(bodyHost);
    currentRowButtons = [];
    const q = (ui.query || "").trim();

    // Helper: map existing session by (surface, role, actor_id, rls_tags) inside selected world
    const sessionByKey = new Map();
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
      const match = entry.session_id
        ? sessions.find((s) => s.session_id === entry.session_id)
        : sessionByKey.get(sessionKey(entry));
      const targetMode = entry.mode || (selWorld ? selWorld.mode : "live");
      const targetWorldId = entry.world_id || (selWorld ? selWorld.world_id : "live");
      recordRecentIdentity(state, {
        ontology: entry.ontology || curOnto,
        world_id: targetWorldId,
        mode: targetMode,
        surface: entry.surface || "role",
        role: entry.role || "",
        actor_id: entry.actor_id || "",
        rls_tags: entry.rls_tags || {},
      });
      if (match) {
        onSwitchSession(match, entry.display_name || entry.role_label || formatActorRole(entry.role));
        return;
      }
      if (typeof onActivateIdentity === "function") {
        onActivateIdentity({
          peer_session_id: entry.peer_session_id || (selWorld && selWorld.peerSessionId) || state.activeSessionId || undefined,
          runtime_module: entry.runtime_module || (selWorld && selWorld.runtimeModule) || (roster && roster.runtime_module) || "",
          db_path: entry.db_path || (selWorld && selWorld.dbPath) || (roster && roster.db_path) || "",
          mode: targetMode,
          world_id: targetWorldId,
          sandbox_peer_session_id: targetMode === "sandbox" ? (entry.peer_session_id || (selWorld ? selWorld.peerSessionId : undefined)) : undefined,
          surface: entry.surface || "role",
          role: entry.role || "",
          actor_id: entry.actor_id || "",
          display_name: entry.display_name || "",
          role_label: entry.role_label || "",
          rls_tags: entry.rls_tags || {},
        });
      }
    };

    const makeActorRow = (entry, { showRoleSubtitle = false } = {}) => {
      const matched = entry.session_id
        ? sessions.find((s) => s.session_id === entry.session_id)
        : sessionByKey.get(sessionKey(entry));
      const isCur = Boolean(matched && matched.session_id === state.activeSessionId);
      const btn = el("button", "oo-switcher-row" + (isCur ? " oo-switcher-row-active" : ""), "");
      btn.type = "button";
      btn.setAttribute("data-oo-switcher-item", entry.actor_id || entry.role || "");
      const left = el("span", "oo-switcher-row-main", "");
      const pfx =
        entry.surface === "mailbox"
          ? "📬 "
          : entry.surface === "public"
            ? "🌐 "
            : entry.actor_type === "agent"
              ? "🤖 "
              : "• ";
      const nameText = entry.display_name || entry.role_label || formatActorRole(entry.role);
      const roleSub = showRoleSubtitle && entry.role_label && entry.role_label !== nameText ? ` · ${entry.role_label}` : "";
      left.textContent = `${pfx}${nameText}${roleSub}`;
      btn.appendChild(left);

      const right = el("span", "oo-switcher-row-meta", "");
      if (entry.is_federated || (entry.external_identity && String(entry.external_identity).startsWith("world://"))) {
        right.appendChild(el("span", "oo-pill oo-pill-info", "🌐 联邦"));
      }
      if (entry.actor_type === "agent") {
        right.appendChild(el("span", "oo-pill", "数字员工"));
      }
      if (Number(entry.personal_pending || 0) > 0) {
        right.appendChild(el("span", "oo-pill oo-pill-warn", `${entry.personal_pending} 待办`));
      }
      if (isCur) right.appendChild(el("span", "oo-switcher-cur-dot", "● 当前"));
      else if (!matched && switcherMode === "directory") right.appendChild(el("span", "oo-switcher-lazy", "点击上岗"));
      btn.appendChild(right);
      btn.addEventListener("click", () => triggerSelect(entry));
      currentRowButtons.push(btn);
      return btn;
    };

    const bodyBox = el("div", "oo-switcher-body");

    // Cross-world linked fractal identities sharing the exact same sovereign external_identity
    const activeExt =
      (active && active.external_identity ? String(active.external_identity) : "") ||
      (state.currentCard && state.currentCard.actor && state.currentCard.actor.external_identity
        ? String(state.currentCard.actor.external_identity)
        : "");
    const linkedFromState = Array.isArray(state.linkedIdentities) ? state.linkedIdentities : [];
    const linkedDerived = activeExt
      ? sessions.filter(
          (s) =>
            s.session_id !== state.activeSessionId &&
            String(s.external_identity || "") === activeExt
        )
      : [];
    const linkedMap = new Map();
    if (activeExt) {
      for (const ls of [...linkedFromState, ...linkedDerived]) {
        if (!ls || String(ls.external_identity || "") !== activeExt) continue;
        if (ls.session_id && ls.session_id === state.activeSessionId) continue;
        const lkey = ls.session_id || `lazy|${ls.ontology || ""}|${ls.role || ""}|${ls.actor_id || ""}`;
        if (!linkedMap.has(lkey) || (ls.session_id && !linkedMap.get(lkey).session_id)) {
          linkedMap.set(lkey, ls);
        }
      }
    }
    const linkedList = Array.from(linkedMap.values()).filter((s) => matchesQuery(s, q));
    if (linkedList.length > 0) {
      const lSec = el("div", "oo-switcher-sec oo-switcher-linked");
      lSec.appendChild(el("div", "oo-switcher-sec-title", "🔗 关联世界身份（跨世界直达）"));
      for (const ls of linkedList) {
        const ontoTxt = ls.ontology_label || ls.ontology || "";
        const rLbl = ls.role_label || formatActorRole(ls.role);
        lSec.appendChild(
          makeActorRow(
            {
              ...ls,
              display_name: `${ontoTxt} · ${rLbl}`,
              role_label: ls.display_name || rLbl,
            },
            { showRoleSubtitle: false }
          )
        );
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
          bodyBox.appendChild(
            makeActorRow(
              {
                ...s,
                role_label: s.role_label || formatActorRole(s.role),
              },
              { showRoleSubtitle: true }
            )
          );
        }
      }
      bodyHost.appendChild(bodyBox);
      return;
    }

    const useRoster = Boolean(
      roster &&
      roster.ontology === curOnto &&
      selWorld &&
      (roster.world_id ? roster.world_id === selWorld.world_id : roster.mode === selWorld.mode)
    );
    const namedAll = [];
    const defaultEntries = [];

    const renderGroupSection = (secTitle, groups) => {
      if (!Array.isArray(groups) || groups.length === 0) return;
      const secWrap = el("div", "oo-switcher-sec");
      secWrap.appendChild(el("div", "oo-switcher-sec-title", secTitle));
      let renderedAny = false;
      for (const grp of groups) {
        const allActors = Array.isArray(grp.actors) ? grp.actors : [];
        const hasNamedActors = allActors.length > 0;
        const effectiveActors = hasNamedActors
          ? allActors
          : grp.default_actor
            ? [grp.default_actor]
            : [];
        for (const a of allActors) namedAll.push({ ...a, ontology: curOnto, world_id: selWorld ? selWorld.world_id : "live", mode: selWorld ? selWorld.mode : "live" });
        if (hasNamedActors && grp.default_actor) {
          defaultEntries.push({ ...grp.default_actor, ontology: curOnto, world_id: selWorld ? selWorld.world_id : "live", mode: selWorld ? selWorld.mode : "live" });
        }
        const matchedActors = effectiveActors.filter((a) => matchesQuery(a, q));
        const grpMatchesSelf = q && matchesQuery({ role: grp.role, role_label: grp.role_label }, q);
        const actorsToShow = grpMatchesSelf && matchedActors.length === 0 ? effectiveActors : matchedActors;
        if (q && actorsToShow.length === 0) continue;
        if (effectiveActors.length === 0) continue;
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
        if (Number(grp.pool_pending || 0) > 0) pendingParts.push(`池内 ${grp.pool_pending} 待领`);
        else if (Number(grp.total_pending || 0) > 0) pendingParts.push(`${grp.total_pending} 在办`);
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
            listEl.appendChild(
              makeActorRow({
                ...a,
                ontology: curOnto,
                world_id: selWorld ? selWorld.world_id : "live",
                mode: selWorld ? selWorld.mode : "live",
              })
            );
          }
          gBox.appendChild(listEl);
        }
        secWrap.appendChild(gBox);
      }
      if (renderedAny) bodyBox.appendChild(secWrap);
    };

    let internalGroups = [];
    let externalGroups = [];
    let publicGroups = [];
    if (useRoster) {
      internalGroups = roster.internal_roles || [];
      externalGroups = roster.external_organs || [];
      publicGroups = Array.isArray(roster.public_portals) ? roster.public_portals : [];
    } else {
      const byRole = new Map();
      for (const s of worldSessions) {
        if (s.surface === "public") {
          publicGroups.push({
            role: s.role || "__public__",
            role_label: s.role_label || "公开服务台",
            surface: "public",
            pool_pending: 0,
            total_pending: 0,
            actors: [{ ...s, role_label: s.role_label || "公开服务台", personal_pending: 0 }],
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
            actors: [],
          });
        }
        byRole.get(k).actors.push({
          ...s,
          role_label: s.role_label || formatActorRole(s.role),
          personal_pending: 0,
        });
      }
      for (const g of byRole.values()) {
        if (g.surface === "mailbox") externalGroups.push(g);
        else internalGroups.push(g);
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
        if (hit) recentEntries.push(hit);
        if (recentEntries.length >= MAX_RECENT) break;
      }
      if (recentEntries.length > 0) {
        const rSec = el("div", "oo-switcher-sec");
        rSec.appendChild(el("div", "oo-switcher-sec-title", "★ 最近常用"));
        for (const r of recentEntries) rSec.appendChild(makeActorRow(r, { showRoleSubtitle: true }));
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
        peer_session_id: (selWorld && selWorld.peerSessionId) || state.activeSessionId || "",
      };
      if (matchesQuery(admEntry, q)) {
        const admSec = el("div", "oo-switcher-sec");
        admSec.setAttribute("data-oo-switcher-admin-section", "1");
        admSec.appendChild(el("div", "oo-switcher-sec-title", "🛡 系统管理"));
        const admRow = makeActorRow(admEntry, { showRoleSubtitle: false });
        admRow.setAttribute("data-oo-switcher-admin-entry", "1");
        admSec.appendChild(admRow);
        bodyBox.appendChild(admSec);
      }
    }

    const otherDefaults = defaultEntries.filter((d) => matchesQuery(d, q));
    const otherWorldSessions = selWorld
      ? ontoSessions.filter((s) => (s.world_id || (s.mode === "sandbox" ? `sb_${String(s.session_id || "").slice(-6)}` : "live")) !== selWorld.world_id && matchesQuery(s, q))
      : [];
    const totalOther = otherDefaults.length + otherWorldSessions.length;
    if (totalOther > 0) {
      const oWrap = el("div", "oo-switcher-sec oo-switcher-other");
      const openNow = Boolean(q) || Boolean(ui.otherOpen) || (allNamedPool.length === 0 && otherDefaults.length > 0);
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
        for (const d of otherDefaults) oList.appendChild(makeActorRow(d, { showRoleSubtitle: false }));
        for (const os of otherWorldSessions) {
          const wLbl = worldDisplayLabel(os.world_id || "", os.mode, sbMap, os.instance_label || os.instance_id || "");
          oList.appendChild(
            makeActorRow(
              {
                ...os,
                display_name: `${os.display_name || os.role_label || formatActorRole(os.role)}（${wLbl}）`,
                role_label: os.role_label || formatActorRole(os.role),
              },
              { showRoleSubtitle: false }
            )
          );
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

    const ontoMap = new Map();
    for (const s of sessions) {
      const o = s.ontology || "";
      if (o && !ontoMap.has(o)) ontoMap.set(o, s.ontology_label || o);
    }

    const worldEntries = [];
    const worldEntryMap = new Map();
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
          dbPath: s.db_path || "",
        };
        worldEntryMap.set(wid, entry);
        worldEntries.push(entry);
      } else {
        const entry = worldEntryMap.get(wid);
        if (!entry.peerSessionId && !isPub) {
          entry.peerSessionId = s.session_id;
          if (!entry.runtimeModule && s.runtime_module) entry.runtimeModule = s.runtime_module;
          if (!entry.dbPath && s.db_path) entry.dbPath = s.db_path;
        }
      }
    }
    const seenWorlds = new Set(worldEntryMap.keys());
    if (worldEntries.length > 0 && !seenWorlds.has(ui.selectedWorldId)) {
      ui.selectedWorldId = seenWorlds.has(activeWorldId) ? activeWorldId : worldEntries[0].world_id;
    }
    const selWorld = worldEntries.find((w) => w.world_id === ui.selectedWorldId) || worldEntries[0] || null;
    const worldSessions = selWorld
      ? ontoSessions.filter((s) => (s.world_id || (s.mode === "sandbox" ? `sb_${String(s.session_id || "").slice(-6)}` : "live")) === selWorld.world_id)
      : ontoSessions;

    const topBox = el("div", "oo-switcher-top");
    const showSearch = switcherMode === "directory" || sessions.length > 5;
    let searchInput = null;
    if (showSearch) {
      searchInput = el("input", "oo-input oo-switcher-search");
      searchInput.type = "text";
      searchInput.placeholder = "🔍 搜索姓名 / 岗位 / 编号…";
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
        if (oKey === curOnto) opt.selected = true;
        ontoSel.appendChild(opt);
      }
      ontoSel.addEventListener("change", () => {
        ui.selectedOnto = ontoSel.value;
        ui.selectedWorldId = "";
        paintPopover();
        if (switcherMode === "directory" && typeof onLoadDirectory === "function") {
          const nextPeer =
            sessions.find((s) => (s.ontology || "") === ui.selectedOnto && (!s.surface || s.surface === "role")) ||
            sessions.find((s) => (s.ontology || "") === ui.selectedOnto);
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
        if (selWorld && w.world_id === selWorld.world_id) opt.selected = true;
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
        if (isComposing) return;
        ui.query = searchInput.value;
        ui.activeRowIdx = -1;
        // Incremental list-only repaint preserves <input> focus and Chinese IME composition!
        paintBodyOnly(ctx);
      });
      searchInput.addEventListener("keydown", (ev) => {
        if (ev.key === "Escape") {
          state._switcherOpen = false;
          popover.style.display = "none";
          toggleBtn.textContent = "切换身份 ▾";
        } else if (ev.key === "ArrowDown" && currentRowButtons.length > 0) {
          ui.activeRowIdx = (ui.activeRowIdx + 1) % currentRowButtons.length;
          if (typeof currentRowButtons[ui.activeRowIdx].focus === "function") currentRowButtons[ui.activeRowIdx].focus();
        } else if (ev.key === "ArrowUp" && currentRowButtons.length > 0) {
          ui.activeRowIdx = (ui.activeRowIdx - 1 + currentRowButtons.length) % currentRowButtons.length;
          if (typeof currentRowButtons[ui.activeRowIdx].focus === "function") currentRowButtons[ui.activeRowIdx].focus();
        } else if (ev.key === "Enter" && currentRowButtons.length > 0) {
          const target = currentRowButtons[ui.activeRowIdx >= 0 ? ui.activeRowIdx : 0];
          if (target) target.click();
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
        const dirRolePeer =
          (active && (!active.surface || active.surface === "role") && active) ||
          sessions.find((s) => (!s.surface || s.surface === "role") && (s.ontology || "") === activeOnto && (s.world_id || (s.mode === "sandbox" ? `sb_${String(s.session_id || "").slice(-6)}` : "live")) === activeWorldId) ||
          sessions.find((s) => (!s.surface || s.surface === "role") && (s.ontology || "") === activeOnto) ||
          sessions.find((s) => !s.surface || s.surface === "role") ||
          active;
        onLoadDirectory(activeWorldId, dirRolePeer ? dirRolePeer.session_id : undefined);
      }
    }
  });

  if (state._switcherOpen) {
    paintPopover();
  }

  return host;
}

export function createSwitcherCallbacks({ state, bridge, extractToolPayload, invokeServerTool, render }) {
  return {
    onSwitchSession: (s, whoText) => {
      if (s.session_id !== state.activeSessionId) state.history = [];
      state._societyOpen = false;
      state.activeSessionId = s.session_id;
      const toolName = s.surface === "mailbox" ? "work_items" : "get_role_handbook";
      const toolArgs =
        s.surface === "mailbox"
          ? { session_id: s.session_id, op: "inbox", ui_initiated: true }
          : { session_id: s.session_id, ui_initiated: true };
      invokeServerTool(toolName, toolArgs, `正在切换到「${whoText}」...`);
    },
    onActivateIdentity: async (spec) => {
      const args = {
        role: spec.role,
        surface: spec.surface || "role",
        actor_id: spec.actor_id,
        mode: spec.mode || "live",
        emit_cards: true,
        ui_initiated: true,
      };
      if (spec.display_name) args.actor_display_name = spec.display_name;
      if (spec.runtime_module) args.runtime_module = spec.runtime_module;
      else if (spec.peer_session_id) args.peer_session_id = spec.peer_session_id;
      if (spec.db_path) args.db_path = spec.db_path;
      if (spec.sandbox_peer_session_id) args.sandbox_peer_session_id = spec.sandbox_peer_session_id;
      if (spec.rls_tags && Object.keys(spec.rls_tags).length > 0) args.rls_tags = spec.rls_tags;
      await invokeServerTool("open_session", args, `正在上岗「${spec.display_name || spec.role_label || spec.role}」...`);
      if (bridge && typeof bridge.callServerTool === "function") {
        try {
          const lres = extractToolPayload(await bridge.callServerTool({ name: "list_active_sessions", arguments: {} }));
          if (lres.sessions) state.sessions = lres.sessions;
          if (lres.data && lres.data.switcher_mode) state.switcherMode = lres.data.switcher_mode;
          render();
        } catch { /* best-effort refresh */ }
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
        const rolePeer =
          allSess.find((s) => (!s.surface || s.surface === "role") && (s.ontology || "") === rawOnto && (s.world_id || (s.mode === "sandbox" ? `sb_${String(s.session_id || "").slice(-6)}` : "live")) === rawWid) ||
          allSess.find((s) => (!s.surface || s.surface === "role") && (s.ontology || "") === rawOnto) ||
          allSess.find((s) => !s.surface || s.surface === "role");
        if (rolePeer) sid = rolePeer.session_id;
      }
      if (!sid || !bridge || typeof bridge.callServerTool !== "function") return;
      state._switcherLoading = true;
      state._switcherError = "";
      try {
        const dirArgs = { session_id: sid, op: "identity_directory", ui_initiated: true };
        if (targetWorldId) dirArgs.world_id = targetWorldId;
        const dres = extractToolPayload(
          await bridge.callServerTool({ name: "world_ops", arguments: dirArgs })
        );
        state._switcherLoading = false;
        if (dres.error) {
          state._switcherError = "当前仅显示已打开会话；未能拉取完整岗位与人员名录，请重启或重连工作台服务后重试。";
        } else {
          const d = dres.data || {};
          if (Array.isArray(d.sessions) && (!targetSessionId || targetSessionId === state.activeSessionId || sid === state.activeSessionId)) {
            state.sessions = d.sessions;
          }
          if (d.switcher_mode) state.switcherMode = d.switcher_mode;
          if (d.roster !== undefined) state.identityRoster = d.roster;
          if (Array.isArray(d.linked_identities)) state.linkedIdentities = d.linked_identities;
          state._allowAdminSwitch = Boolean(d.allow_admin_switch && d.switcher_mode !== "production");
          state._adminIdentity = state._allowAdminSwitch && d.admin_identity ? d.admin_identity : null;
          state._switcherError = "";
        }
        if (state._switcherOpen) render();
      } catch {
        state._switcherLoading = false;
        state._switcherError = "当前仅显示已打开会话；未能拉取完整岗位与人员名录，请重启或重连工作台服务后重试。";
        if (state._switcherOpen) render();
      }
    },
  };
}
