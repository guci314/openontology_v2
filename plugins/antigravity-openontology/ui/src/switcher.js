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

export function identityKey(item) {
  if (!item) return "";
  const onto = String(item.ontology || "");
  const wid = String(item.world_id || (item.mode === "sandbox" ? "sandbox" : "live"));
  const surf = String(item.surface || "role");
  const role = String(item.role || "");
  const aid = String(item.actor_id || "");
  return `${onto}|${wid}|${surf}|${role}|${aid}`;
}

function worldDisplayLabel(worldId, mode, sandboxIndexMap) {
  if (mode !== "sandbox" || worldId === "live") return "正式库";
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

export function renderIdentitySwitcher(el, clearNode, state, { formatActorRole, onSwitchSession, onActivateIdentity, onLoadDirectory }) {
  const sessions = Array.isArray(state.sessions) ? state.sessions : [];
  const active = sessions.find((s) => s.session_id === state.activeSessionId) || sessions[0] || null;
  const switcherMode = state.switcherMode === "production" ? "production" : "directory";
  const roster = switcherMode === "directory" && state.identityRoster ? state.identityRoster : null;

  const host = el("div", "oo-switcher-wrap");
  host.setAttribute("data-oo-switcher-mode", switcherMode);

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
  const curIcon = active && active.surface === "mailbox" ? "📬" : "👤";
  const curRoleDisp = active ? active.role_label || formatActorRole(active.role) : "未选择岗位";
  const curWho = active && active.display_name && active.display_name !== curRoleDisp
    ? `${active.display_name} · ${curRoleDisp}`
    : curRoleDisp;
  const curWorldText = active ? worldDisplayLabel(activeWorldId, active.mode, activeSbMap) : "";

  const curSpan = el("span", "oo-switcher-current", `${curIcon} ${curWho}`);
  bar.appendChild(curSpan);
  if (curWorldText) {
    const wCls = active && active.mode === "sandbox" ? "oo-badge oo-badge-sandbox" : "oo-badge oo-badge-live";
    bar.appendChild(el("span", wCls, curWorldText));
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
    };
  }
  const ui = state._switcherUi;
  if (!ui.selectedOnto || !sessions.some((s) => (s.ontology || "") === ui.selectedOnto)) {
    ui.selectedOnto = activeOnto;
    ui.selectedWorldId = activeWorldId;
  }

  const paintPopover = () => {
    clearNode(popover);
    const q = (ui.query || "").trim();
    const curOnto = ui.selectedOnto || activeOnto;
    const sbMap = buildSandboxMap(curOnto);
    const ontoSessions = sessions.filter((s) => (s.ontology || "") === curOnto);

    // Distinct ontologies
    const ontoMap = new Map();
    for (const s of sessions) {
      const o = s.ontology || "";
      if (o && !ontoMap.has(o)) ontoMap.set(o, s.ontology_label || o);
    }

    // Distinct worlds for current ontology
    const worldEntries = [];
    const seenWorlds = new Set();
    for (const s of ontoSessions) {
      const wid = s.world_id || (s.mode === "sandbox" ? `sb_${String(s.session_id || "").slice(-6)}` : "live");
      if (!seenWorlds.has(wid)) {
        seenWorlds.add(wid);
        worldEntries.push({
          world_id: wid,
          mode: s.mode === "sandbox" ? "sandbox" : "live",
          label: worldDisplayLabel(wid, s.mode, sbMap),
          peerSessionId: s.session_id,
          runtimeModule: s.runtime_module || "",
          dbPath: s.db_path || "",
        });
      }
    }
    if (worldEntries.length > 0 && !seenWorlds.has(ui.selectedWorldId)) {
      ui.selectedWorldId = worldEntries[0].world_id;
    }
    const selWorld = worldEntries.find((w) => w.world_id === ui.selectedWorldId) || worldEntries[0] || null;
    const worldSessions = selWorld
      ? ontoSessions.filter((s) => (s.world_id || (s.mode === "sandbox" ? `sb_${String(s.session_id || "").slice(-6)}` : "live")) === selWorld.world_id)
      : ontoSessions;

    // 1. Search bar + Scope filters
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
      });
      scopeRow.appendChild(wSel);
    } else if (selWorld) {
      scopeRow.appendChild(el("span", selWorld.mode === "sandbox" ? "oo-badge oo-badge-sandbox" : "oo-badge oo-badge-live", selWorld.label));
    }

    topBox.appendChild(scopeRow);
    popover.appendChild(topBox);

    // Helper: map existing session by (surface, role, actor_id) inside selected world
    const sessionByKey = new Map();
    for (const s of worldSessions) {
      sessionByKey.set(`${s.surface || "role"}|${s.role || ""}|${s.actor_id || ""}`, s);
    }

    const rowButtons = [];
    const triggerSelect = (entry) => {
      state._switcherOpen = false;
      popover.style.display = "none";
      toggleBtn.textContent = "切换身份 ▾";
      const match = entry.session_id
        ? sessions.find((s) => s.session_id === entry.session_id)
        : sessionByKey.get(`${entry.surface || "role"}|${entry.role || ""}|${entry.actor_id || ""}`);
      recordRecentIdentity(state, {
        ontology: entry.ontology || curOnto,
        world_id: entry.world_id || (selWorld ? selWorld.world_id : "live"),
        mode: entry.mode || (selWorld ? selWorld.mode : "live"),
        surface: entry.surface || "role",
        role: entry.role || "",
        actor_id: entry.actor_id || "",
      });
      if (match) {
        onSwitchSession(match, entry.display_name || entry.role_label || formatActorRole(entry.role));
        return;
      }
      if (typeof onActivateIdentity === "function") {
        onActivateIdentity({
          runtime_module: entry.runtime_module || (selWorld && selWorld.runtimeModule) || (roster && roster.runtime_module) || "",
          db_path: entry.db_path || (selWorld && selWorld.dbPath) || (roster && roster.db_path) || "",
          mode: entry.mode || (selWorld ? selWorld.mode : "live"),
          world_id: entry.world_id || (selWorld ? selWorld.world_id : "live"),
          sandbox_peer_session_id: selWorld && selWorld.mode === "sandbox" ? selWorld.peerSessionId : undefined,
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
        : sessionByKey.get(`${entry.surface || "role"}|${entry.role || ""}|${entry.actor_id || ""}`);
      const isCur = Boolean(matched && matched.session_id === state.activeSessionId);
      const btn = el("button", "oo-switcher-row" + (isCur ? " oo-switcher-row-active" : ""), "");
      btn.type = "button";
      btn.setAttribute("data-oo-switcher-item", entry.actor_id || entry.role || "");
      const left = el("span", "oo-switcher-row-main", "");
      const pfx = entry.surface === "mailbox" ? "📬 " : "• ";
      const nameText = entry.display_name || entry.role_label || formatActorRole(entry.role);
      const roleSub = showRoleSubtitle && entry.role_label && entry.role_label !== nameText ? ` · ${entry.role_label}` : "";
      left.textContent = `${pfx}${nameText}${roleSub}`;
      btn.appendChild(left);

      const right = el("span", "oo-switcher-row-meta", "");
      if (Number(entry.personal_pending || 0) > 0) {
        right.appendChild(el("span", "oo-pill oo-pill-warn", `${entry.personal_pending} 待办`));
      }
      if (isCur) right.appendChild(el("span", "oo-switcher-cur-dot", "● 当前"));
      else if (!matched && switcherMode === "directory") right.appendChild(el("span", "oo-switcher-lazy", "点击上岗"));
      btn.appendChild(right);
      btn.addEventListener("click", () => triggerSelect(entry));
      rowButtons.push(btn);
      return btn;
    };

    const bodyBox = el("div", "oo-switcher-body");

    // === MODE A: PRODUCTION REAL-EMPLOYEE VIEW ===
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
      popover.appendChild(bodyBox);
    } else {
      // === MODE B: DEMO / SANDBOX / ADMIN DIRECTORY SWITCHER ===
      const useRoster = Boolean(roster && roster.ontology === curOnto && selWorld && roster.mode === selWorld.mode);
      const namedAll = [];
      const defaultEntries = [];

      const renderGroupSection = (secTitle, groups) => {
        if (!Array.isArray(groups) || groups.length === 0) return;
        const secWrap = el("div", "oo-switcher-sec");
        secWrap.appendChild(el("div", "oo-switcher-sec-title", secTitle));
        let renderedAny = false;
        for (const grp of groups) {
          const allActors = Array.isArray(grp.actors) ? grp.actors : [];
          for (const a of allActors) namedAll.push({ ...a, ontology: curOnto, world_id: selWorld ? selWorld.world_id : "live", mode: selWorld ? selWorld.mode : "live" });
          if (grp.default_actor) {
            defaultEntries.push({ ...grp.default_actor, ontology: curOnto, world_id: selWorld ? selWorld.world_id : "live", mode: selWorld ? selWorld.mode : "live" });
          }
          const matchedActors = allActors.filter((a) => matchesQuery(a, q));
          const grpMatchesSelf = q && matchesQuery({ role: grp.role, role_label: grp.role_label }, q);
          const actorsToShow = grpMatchesSelf && matchedActors.length === 0 ? allActors : matchedActors;
          if (q && actorsToShow.length === 0) continue;
          if (allActors.length === 0) continue;
          renderedAny = true;

          const gKey = `${curOnto}|${grp.surface}|${grp.role}`;
          const hasCurInside = actorsToShow.some((a) => {
            const m = sessionByKey.get(`${a.surface}|${a.role}|${a.actor_id}`);
            return m && m.session_id === state.activeSessionId;
          });
          const defaultExpanded = Boolean(q) || hasCurInside || allActors.length <= AUTO_COLLAPSE_THRESHOLD;
          const isExpanded = ui.expandedGroups.has(gKey) ? Boolean(ui.expandedGroups.get(gKey)) : defaultExpanded;

          const gBox = el("div", "oo-switcher-group");
          const pendingParts = [];
          if (Number(grp.pool_pending || 0) > 0) pendingParts.push(`池内 ${grp.pool_pending} 待领`);
          else if (Number(grp.total_pending || 0) > 0) pendingParts.push(`${grp.total_pending} 在办`);
          const gMeta = `${allActors.length} 人${pendingParts.length ? ` · ${pendingParts.join(" · ")}` : ""}`;
          const gBtn = el("button", "oo-switcher-group-head", `${isExpanded ? "▾" : "▸"} ${grp.role_label}（${gMeta}）`);
          gBtn.type = "button";
          gBtn.setAttribute("data-oo-switcher-group", grp.role);
          gBtn.addEventListener("click", () => {
            ui.expandedGroups.set(gKey, !isExpanded);
            paintPopover();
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

      // Build groups either from server lightweight roster OR synthesized from active sessions
      let internalGroups = [];
      let externalGroups = [];
      if (useRoster) {
        internalGroups = roster.internal_roles || [];
        externalGroups = roster.external_organs || [];
      } else {
        const byRole = new Map();
        for (const s of worldSessions) {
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

      // Recent section (top 4 in current ontology & world, hidden while actively searching)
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

      renderGroupSection("内部岗位", internalGroups);
      renderGroupSection("外部终端", externalGroups);

      // Folded "其它（通用默认视角 / 其它沙盘）" section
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
          paintPopover();
        });
        oWrap.appendChild(oToggle);
        if (openNow) {
          const oList = el("div", "oo-switcher-group-list");
          for (const d of otherDefaults) oList.appendChild(makeActorRow(d, { showRoleSubtitle: false }));
          for (const os of otherWorldSessions) {
            const wLbl = worldDisplayLabel(os.world_id || "", os.mode, sbMap);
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

      if (rowButtons.length === 0) {
        bodyBox.appendChild(el("div", "oo-kv", q ? `未找到匹配「${q}」的人员或岗位` : "当前业务暂无可切换身份"));
      }
      popover.appendChild(bodyBox);
    }

    if (searchInput) {
      searchInput.addEventListener("input", () => {
        ui.query = searchInput.value;
        ui.activeRowIdx = -1;
        paintPopover();
        const refocused = popover.querySelector('[data-oo-switcher-search="1"]');
        if (refocused && typeof refocused.focus === "function") refocused.focus();
      });
      searchInput.addEventListener("keydown", (ev) => {
        if (ev.key === "Escape") {
          state._switcherOpen = false;
          popover.style.display = "none";
          toggleBtn.textContent = "切换身份 ▾";
        } else if (ev.key === "ArrowDown" && rowButtons.length > 0) {
          ui.activeRowIdx = (ui.activeRowIdx + 1) % rowButtons.length;
          if (typeof rowButtons[ui.activeRowIdx].focus === "function") rowButtons[ui.activeRowIdx].focus();
        } else if (ev.key === "ArrowUp" && rowButtons.length > 0) {
          ui.activeRowIdx = (ui.activeRowIdx - 1 + rowButtons.length) % rowButtons.length;
          if (typeof rowButtons[ui.activeRowIdx].focus === "function") rowButtons[ui.activeRowIdx].focus();
        } else if (ev.key === "Enter" && rowButtons.length > 0) {
          const target = rowButtons[ui.activeRowIdx >= 0 ? ui.activeRowIdx : 0];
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
      paintPopover();
      if (switcherMode === "directory" && typeof onLoadDirectory === "function") {
        onLoadDirectory();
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
      state.activeSessionId = s.session_id;
      const toolName = s.surface === "mailbox" ? "work_items" : "get_role_handbook";
      const toolArgs = s.surface === "mailbox" ? { session_id: s.session_id, op: "inbox" } : { session_id: s.session_id };
      invokeServerTool(toolName, toolArgs, `正在切换到「${whoText}」...`);
    },
    onActivateIdentity: async (spec) => {
      const args = {
        runtime_module: spec.runtime_module, role: spec.role, surface: spec.surface || "role",
        actor_id: spec.actor_id, mode: spec.mode || "live", emit_cards: true,
      };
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
    onLoadDirectory: async () => {
      if (!state.activeSessionId || !bridge || typeof bridge.callServerTool !== "function") return;
      try {
        const dres = extractToolPayload(
          await bridge.callServerTool({ name: "world_ops", arguments: { session_id: state.activeSessionId, op: "identity_directory" } })
        );
        const d = dres.data || {};
        if (Array.isArray(d.sessions)) state.sessions = d.sessions;
        if (d.switcher_mode) state.switcherMode = d.switcher_mode;
        if (d.roster !== undefined) state.identityRoster = d.roster;
        if (state._switcherOpen) render();
      } catch { /* best-effort directory load */ }
    },
  };
}
