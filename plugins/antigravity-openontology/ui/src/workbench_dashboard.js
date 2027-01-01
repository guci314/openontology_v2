/**
 * Metamodel-Driven Situation-First Workbench UI (100% Domain-Agnostic M2).
 *
 * Replaces raw API button walls & entity pill piles with:
 *   1. Collapsible `? 岗位指引` SOP drawer (off the hero screen by default).
 *   2. Persistent left navigation grouped by `Entity.kind` (auto-collapses to top strip on DSH <= 560px).
 *   3. Top `ledger` KPI metric strip OR empty-world First-Time Onboarding Guide Card.
 *   4. Central "此刻待处理" live non-terminal document queues with Action-in-Row buttons
 *      (and matching Action-in-Row + `[+ 新增...]` creation buttons on Entity table views).
 *   5. Semantic button styling (`danger` ONLY for destructive/explicit-confirm actions, never normal outbox writes).
 */

import {
  ENUM_VALUE_FIELDS,
  formatActionLabel,
  formatFieldLabel,
  formatRoleLabel,
  formatStatus,
  formatValue,
  semanticPillClass,
  splitServiceTarget,
} from "./formatters.js";

export function resolveOutboxStatusPill(ob, isSandboxCommitted = false) {
  if (!ob || typeof ob !== "object") return null;
  const rawSt = String(
    ob.outbox_status || ob.status || (ob.outbox_result && ob.outbox_result.status) || ""
  ).toUpperCase();
  const isSandboxOb = Boolean(
    isSandboxCommitted ||
      rawSt === "SANDBOX_INTERCEPTED" ||
      (ob.outbox_result && (ob.outbox_result.sandbox_intercepted || ob.outbox_result.intercepted))
  );
  if (isSandboxOb) return { cls: "oo-pill oo-pill-warn", text: "沙盘已熔断" };
  if (ob.outbox_result && typeof ob.outbox_result === "object") {
    const isRejOb = Boolean(
      ob.outbox_result.rejected || String(ob.outbox_result.outcome || "").startsWith("rejected")
    );
    return {
      cls: isRejOb ? "oo-pill oo-pill-err" : "oo-pill oo-pill-ok",
      text: isRejOb ? "对端拒收已处理" : "已同步完成",
    };
  }
  return null;
}

export function clearStaleReadonlyResult(state, err = null, submittedParams = null) {
  if (!state || !state.currentCard || state.currentCard.card_type !== "service") return false;
  const p = state.currentCard.payload || {};
  if (p.phase !== "readonly_result" && !(p.target && p.target.readonly)) return false;
  const nextPayload = {
    ...p,
    return_value: null,
    diffs: [],
    ...(submittedParams && typeof submittedParams === "object" ? { params: { ...submittedParams } } : {}),
    ...(err
      ? {
          phase: "rejected",
          error: {
            code: String(err.code || "QUERY_FAILED"),
            message: String(err.message || err),
          },
        }
      : {}),
  };
  state.currentCard = {
    ...state.currentCard,
    ...(err ? { subtitle: "查询校验未通过，请修正参数后重试" } : {}),
    payload: nextPayload,
  };
  return true;
}

export function attachTableScrollCue(el, wrapEl) {
  if (!wrapEl || typeof requestAnimationFrame !== "function") return;
  const syncCue = () => {
    if (!wrapEl.isConnected || !wrapEl.parentNode) return;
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

export function ingestRoleDashboardMeta(state, parsed) {
  if (!parsed || !parsed.data || !parsed.data.role_dashboard_meta) return;
  const rm = parsed.data.role_dashboard_meta;
  const sid = (parsed.card && parsed.card.session_id) || parsed.data.active_session_id || state.activeSessionId;
  if (!sid || !rm || !rm.dashboard) return;
  if (!state._dashboardBySession) state._dashboardBySession = {};
  state._dashboardBySession[sid] = {
    dashboard: rm.dashboard,
    worldDisplayName: rm.dashboard.world_display_name || "",
    sops: Array.isArray(rm.sops) ? rm.sops : [],
    managedPublicRoles: Array.isArray(rm.managed_public_roles) ? rm.managed_public_roles : [],
    institutionalMemory: rm.institutional_memory && typeof rm.institutional_memory === "object" ? rm.institutional_memory : null,
  };
}

export function syncDashboardCache(state, isPublicActive) {
  if (
    state.currentCard &&
    state.currentCard.card_type === "role" &&
    !isPublicActive &&
    state.currentCard.payload &&
    state.currentCard.payload.dashboard
  ) {
    if (!state._dashboardBySession) state._dashboardBySession = {};
    const cSid = state.currentCard.session_id || state.activeSessionId;
    const sops = Array.isArray(state.currentCard.payload.role && state.currentCard.payload.role.sops)
      ? state.currentCard.payload.role.sops
      : [];
    const managedPublicRoles = Array.isArray(state.currentCard.payload.role && state.currentCard.payload.role.managed_public_roles)
      ? state.currentCard.payload.role.managed_public_roles
      : [];
    const institutionalMemory =
      state.currentCard.payload.role &&
      state.currentCard.payload.role.institutional_memory &&
      typeof state.currentCard.payload.role.institutional_memory === "object"
        ? state.currentCard.payload.role.institutional_memory
        : null;
    const roleTitle = String(
      (state.currentCard.payload && state.currentCard.payload.role && state.currentCard.payload.role.display_name) ||
        state.currentCard.title ||
        ""
    ).replace(/\s*·\s*上岗工作台$/, "");
    if (cSid) {
      state._dashboardBySession[cSid] = {
        dashboard: state.currentCard.payload.dashboard,
        worldDisplayName: state.currentCard.payload.dashboard.world_display_name || "",
        roleDisplayName: roleTitle,
        sops,
        managedPublicRoles,
        institutionalMemory,
      };
    }
    state._activeRoleSops = sops;
    state._activeRoleMemory = institutionalMemory;
  }
  const activeSid = (state.currentCard && state.currentCard.session_id) || state.activeSessionId;
  const entry = !isPublicActive && activeSid && state._dashboardBySession ? state._dashboardBySession[activeSid] : null;
  if (entry) {
    state._activeRoleSops = entry.sops || [];
    state._activeRoleMemory = entry.institutionalMemory || null;
  } else if (isPublicActive && state.currentCard && state.currentCard.payload && state.currentCard.payload.role) {
    state._activeRoleMemory = state.currentCard.payload.role.institutional_memory || null;
  }
  return { activeSid, entry };
}

export function mountSituationLayout(el, state, { activeSid, dashEntry, cardEl, invokeServerTool, render }) {
  if (!dashEntry || !dashEntry.dashboard || !state.currentCard || state.currentCard.card_type === "mailbox") {
    return cardEl;
  }
  const wbLayout = el("div", "oo-wb-layout");
  wbLayout.setAttribute("data-oo-wb-layout", "1");
  const curView =
    state.currentCard.card_type === "role"
      ? state._wbSubView === "inbox"
        ? "inbox"
        : "home"
      : state.currentCard.card_type === "entity"
        ? "entity"
        : "other";
  const curEnt = state.currentCard.card_type === "entity" ? state.currentCard.payload && state.currentCard.payload.entity_type : "";
  let liveInboxCount = Number(dashEntry.dashboard.inbox_count || 0);
  if (
    state.currentCard.card_type === "role" &&
    Array.isArray(state.currentCard.payload && state.currentCard.payload.replies) &&
    state.dismissedReplies &&
    state.dismissedReplies.size > 0
  ) {
    const dismissedNow = state.currentCard.payload.replies.filter(
      (r) => r && r.item_id && state.dismissedReplies.has(r.item_id)
    ).length;
    liveInboxCount = Math.max(0, liveInboxCount - dismissedNow);
  }
  const navDash = { ...dashEntry.dashboard, inbox_count: liveInboxCount };
  wbLayout.appendChild(
    renderSituationSidebar(el, navDash, {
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
        const fallbackRoleTitle =
          dashEntry.roleDisplayName ||
          (curRoleCode && curRoleMap && curRoleMap[curRoleCode]) ||
          (state.currentCard && state.currentCard.actor && state.currentCard.actor.role_label) ||
          "工作台";
        const rootHome =
          (state.history.length > 0 && state.history[0] && state.history[0].card_type === "role" && state.history[0]) ||
          (state.currentCard && state.currentCard.card_type === "role" && state.currentCard) || {
            card_type: "role",
            session_id: activeSid,
            title: fallbackRoleTitle,
            _ooWriteGen: -1,
          };
        state.history = [rootHome];
        invokeServerTool(
          "query_objects",
          { session_id: activeSid, entity: ename, limit: 20, view_mode: "table" },
          `正在加载 ${elbl}...`,
          { replaceTop: true }
        );
      },
      onSelectInbox: () => {
        state._wbSubView = "inbox";
        state.history = [];
        if (state.currentCard && state.currentCard.card_type === "role") render();
        else invokeServerTool("get_role_handbook", { session_id: activeSid }, "正在加载协作待办...", { replaceTop: true });
      },
    })
  );
  const mainHost = el("div", "oo-wb-main");
  mainHost.setAttribute("data-oo-wb-main", "1");
  mainHost.appendChild(cardEl);
  wbLayout.appendChild(mainHost);
  return wbLayout;
}

export function renderRoleRepliesSection(el, host, card, state, { renderWorkItemAction, render }) {
  const p = card.payload || {};
  const roleLabels = p.role_labels && typeof p.role_labels === "object" ? p.role_labels : {};
  const fieldLabels = p.field_labels && typeof p.field_labels === "object" ? p.field_labels : {};
  const allReplies = Array.isArray(p.replies) ? p.replies : [];
  const replies = allReplies.filter((rwi) => !state.dismissedReplies || !state.dismissedReplies.has(rwi.item_id));
  if (replies.length === 0) return;
  host.appendChild(el("div", "oo-sec-title", `收到协作回执（${replies.length}）`));
  for (const rwi of replies) {
    const box = el("div", "oo-item");
    const top = el("div", "oo-item-top");
    top.appendChild(el("span", "oo-badge oo-badge-role", rwi.item_id || "回执"));
    const stCls = rwi.status === "REJECTED" ? "oo-badge oo-badge-danger" : "oo-badge oo-badge-ok";
    top.appendChild(el("span", stCls, formatStatus(rwi.status || "COMPLETED")));
    const tgtLabel = rwi.to_target_label || formatRoleLabel(rwi.to_target, roleLabels);
    if (tgtLabel) top.appendChild(el("span", "", `回报方：${tgtLabel}`));
    if (rwi.claimed_by) top.appendChild(el("span", "oo-badge", `经办人：${rwi.claimed_by_label || rwi.claimed_by}`));
    box.appendChild(top);
    if (rwi.summary) box.appendChild(el("div", "", rwi.summary));
    const rpVals = rwi.result_payload && typeof rwi.result_payload === "object"
      ? Object.values(rwi.result_payload).map((v) => String(v ?? "").trim())
      : [];
    const dupRes = rwi.resolution && rpVals.includes(String(rwi.resolution).trim());
    if (rwi.resolution && !dupRes) box.appendChild(el("div", "oo-kv", `回执结论：${rwi.resolution}`));
    if (rwi.result_payload && Object.keys(rwi.result_payload).length > 0) {
      const rfLabels = rwi.result_field_labels && typeof rwi.result_field_labels === "object" ? rwi.result_field_labels : {};
      const rpKv = el("div", "oo-kv");
      for (const [k, v] of Object.entries(rwi.result_payload)) {
        if (v === null || v === undefined || v === "") continue;
        const kLbl = formatFieldLabel(k, rfLabels[k] || "", fieldLabels);
        const vStr = formatValue(v, k);
        rpKv.appendChild(el("span", "oo-badge", `${kLbl}：${vStr}`));
      }
      if (rpKv.children.length > 0) box.appendChild(rpKv);
    }
    const bar = el("div", "oo-actions");
    if (Array.isArray(rwi.actions)) {
      for (const act of rwi.actions) bar.appendChild(renderWorkItemAction(act, box));
    }
    const ackBtn = el("button", "oo-btn", "✓ 已知悉");
    ackBtn.type = "button";
    ackBtn.addEventListener("click", () => {
      if (rwi.item_id && state.dismissedReplies) state.dismissedReplies.add(rwi.item_id);
      render();
    });
    bar.appendChild(ackBtn);
    box.appendChild(bar);
    host.appendChild(box);
  }
}

export function renderRoleInboxSection(el, host, card, { renderWorkItemAction, showEmpty = true }) {
  const p = card.payload || {};
  const inbox = p.inbox || {};
  const roleLabels = p.role_labels && typeof p.role_labels === "object" ? p.role_labels : {};
  const items = Array.isArray(inbox.items) ? inbox.items : [];
  if (items.length > 0) {
    host.appendChild(
      el("div", "oo-sec-title", `协作待办收件箱（待处理 ${inbox.open_count ?? 0} · 处理中 ${inbox.in_progress_count ?? 0}）`)
    );
    for (const wi of items) {
      const box = el("div", "oo-item");
      const top = el("div", "oo-item-top");
      top.appendChild(el("span", "oo-badge oo-badge-role", wi.item_id || "协作待办"));
      const stCls = wi.status === "IN_PROGRESS" ? "oo-badge oo-badge-warn" : "oo-badge";
      top.appendChild(el("span", stCls, formatStatus(wi.status || "OPEN")));
      const fromDisp = wi.from_role_label || formatRoleLabel(wi.from_role, roleLabels);
      if (fromDisp) top.appendChild(el("span", "", `发起方：${fromDisp}`));
      if (wi.assignee_actor_id) top.appendChild(el("span", "oo-badge", `指定：${wi.assignee_label || wi.assignee_actor_id}`));
      if (wi.claimed_by) top.appendChild(el("span", "oo-badge oo-badge-warn", `经办人：${wi.claimed_by_label || wi.claimed_by}`));
      if (wi.operation) top.appendChild(el("span", "oo-badge", wi.operation_label || formatStatus(wi.operation)));
      box.appendChild(top);
      if (wi.summary) box.appendChild(el("div", "", wi.summary));
      if (Array.isArray(wi.actions) && wi.actions.length > 0) {
        const bar = el("div", "oo-actions");
        for (const act of wi.actions) bar.appendChild(renderWorkItemAction(act, box, wi.result_schema || null));
        box.appendChild(bar);
      }
      host.appendChild(box);
    }
  } else if (showEmpty) {
    host.appendChild(el("div", "oo-sec-title", "协作待办收件箱"));
    host.appendChild(el("div", "oo-kv", "暂无跨岗位指派待办"));
  }
}

export function dispatchInlineAction(act, sid, { invokeServerTool, executeWriteAction }) {
  if (!act || !act.action) return;
  const label = act.label || formatActionLabel(act.action, act.description);
  const prefill = act.prefill && typeof act.prefill === "object" ? { ...act.prefill } : {};
  // P1-1 Safety: Only actions with ZERO remaining editable fields (required OR default-valued) may direct-execute;
  // any action exposing editable parameters opens the prefilled form for operator review first!
  const needsForm = Boolean(act.has_extra_required || act.has_editable_params);
  const reqConfirm = Boolean(act.requires_confirm);
  if (needsForm) {
    return invokeServerTool(
      "dry_run_action",
      { session_id: sid, action: act.action, params: prefill, form_only: true },
      `正在打开「${label}」表单...`
    );
  }
  if (reqConfirm) {
    return invokeServerTool(
      "dry_run_action",
      { session_id: sid, action: act.action, params: prefill, form_only: false },
      `正在试算「${label}」变更影响...`
    );
  }
  return executeWriteAction({
    sessionId: sid,
    action: act.action,
    params: prefill,
    niceLabel: label,
    directCommit: true,
  });
}

export function dispatchGlobalAction(op, sid, { invokeServerTool, executeWriteAction }) {
  if (!op) return;
  const actionName = op.name || op.action;
  const label = op.label || formatActionLabel(actionName, op.description);
  const reqConfirm = Boolean(op.requires_confirm);
  const schema = op.input_schema;
  const propCount = schema && schema.properties ? Object.keys(schema.properties).length : 0;
  // P1-1 Safety: Creation buttons ([+ 新增...]) and any action with editable params (even all defaults) MUST open the form!
  const needsForm = Boolean(
    op.is_creation ||
      op.has_extra_required ||
      op.has_editable_params ||
      propCount > 0 ||
      (op.has_extra_required === undefined && op.has_editable_params === undefined && !schema)
  );
  if (!needsForm) {
    if (reqConfirm) {
      return invokeServerTool(
        "dry_run_action",
        { session_id: sid, action: actionName, params: {}, form_only: false },
        `正在试算「${label}」变更影响...`
      );
    }
    return executeWriteAction({
      sessionId: sid,
      action: actionName,
      params: {},
      niceLabel: label,
      directCommit: true,
    });
  }
  return invokeServerTool(
    "dry_run_action",
    { session_id: sid, action: actionName, params: {}, form_only: true },
    `正在打开「${label}」表单...`
  );
}

export function renderSopDrawer(el, state, { onClose }) {
  const sops = Array.isArray(state._activeRoleSops) ? state._activeRoleSops : [];
  const wrap = el("div", "oo-card-wrap oo-sop-drawer");
  wrap.setAttribute("data-oo-sop-drawer", "1");
  const head = el("div", "oo-head");
  head.appendChild(el("span", "oo-badge oo-badge-role", "📖 岗位操作指引"));
  head.appendChild(el("span", "oo-title", `本岗位操作规程（${sops.length} 项）`));
  const closeBtn = el("button", "oo-btn", "收起");
  closeBtn.type = "button";
  closeBtn.setAttribute("data-oo-sop-drawer-close", "1");
  closeBtn.addEventListener("click", () => onClose && onClose());
  head.appendChild(closeBtn);
  wrap.appendChild(head);

  const body = el("div", "oo-body");
  if (sops.length === 0) {
    body.appendChild(el("div", "oo-kv", "当前岗位暂无额外操作指引。"));
  } else {
    for (const s of sops) {
      const box = el("div", "oo-item");
      const top = el("div", "oo-item-top");
      top.appendChild(el("strong", "", s.trigger || s.name || "操作指引"));
      box.appendChild(top);
      if (s.instructions) box.appendChild(el("div", "", s.instructions));
      body.appendChild(box);
    }
  }
  wrap.appendChild(body);
  return wrap;
}

export function renderSituationSidebar(el, dashboard, { activeView, activeEntity, onSelectHome, onSelectEntity, onSelectInbox }) {
  const aside = el("aside", "oo-wb-sidebar");
  aside.setAttribute("data-oo-wb-sidebar", "1");

  const homeBtn = el("button", "oo-wb-nav-item" + (activeView === "home" ? " oo-wb-nav-active" : ""), "");
  homeBtn.type = "button";
  homeBtn.setAttribute("data-oo-wb-nav", "home");
  homeBtn.appendChild(el("span", "oo-wb-nav-label", "📌 今日工作台"));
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
    ibBtn.appendChild(el("span", "oo-wb-nav-label", "📥 协作待办"));
    if (dashboard.inbox_count > 0) {
      ibBtn.appendChild(el("span", "oo-wb-nav-badge oo-wb-nav-badge-warn", String(dashboard.inbox_count)));
    }
    ibBtn.addEventListener("click", () => onSelectInbox && onSelectInbox());
    ibGroup.appendChild(ibBtn);
    aside.appendChild(ibGroup);
  }

  return aside;
}

export function renderEntityTableCreateButtons(el, createActions, sid, { invokeServerTool, executeWriteAction }) {
  if (!Array.isArray(createActions) || createActions.length === 0) return null;
  const bar = el("div", "oo-actions oo-actions-inline oo-wb-table-creates");
  for (const act of createActions) {
    const isDanger = act.style === "danger";
    const btn = el(
      "button",
      isDanger ? "oo-btn oo-btn-danger" : "oo-btn oo-btn-primary",
      `${isDanger ? "⚠" : "+"} ${act.label || formatActionLabel(act.action, act.description)}`
    );
    btn.type = "button";
    btn.setAttribute("data-oo-table-create", act.action || "");
    btn.title = act.description || act.action || "";
    btn.addEventListener("click", () => dispatchGlobalAction(act, sid, { invokeServerTool, executeWriteAction }));
    bar.appendChild(btn);
  }
  return bar;
}

export function renderRowActionButtons(el, actions, pkStr, sid, { invokeServerTool, executeWriteAction }) {
  const host = el("div", "oo-wb-row-actions");
  host.setAttribute("data-oo-row-actions", String(pkStr || ""));
  for (const act of actions || []) {
    const isDanger = act.style === "danger";
    const btn = el(
      "button",
      "oo-btn oo-btn-sm " + (isDanger ? "oo-btn-danger" : "oo-btn-primary"),
      act.label || formatActionLabel(act.action, act.description)
    );
    btn.type = "button";
    btn.setAttribute("data-oo-row-action", act.action || "");
    btn.title = act.description || act.action || "";
    btn.addEventListener("click", (ev) => {
      if (ev && typeof ev.stopPropagation === "function") ev.stopPropagation();
      dispatchInlineAction(act, sid, { invokeServerTool, executeWriteAction });
    });
    host.appendChild(btn);
  }
  return host;
}

export function renderSituationHome(
  el,
  card,
  state,
  { invokeServerTool, executeWriteAction, renderInboxSection, renderRepliesSection, onToggleStaffQueue, render }
) {
  const p = card.payload || {};
  const d = p.dashboard || {};
  const sid = card.session_id || state.activeSessionId;
  const wrap = el("div", "oo-wb-home");
  wrap.setAttribute("data-oo-wb-home", "1");

  // Inbox-focused subview triggered from left sidebar "📥 协作待办"
  if (state._wbSubView === "inbox") {
    const ibHead = el("div", "oo-wb-section-head");
    ibHead.appendChild(el("div", "oo-wb-section-title", "📥 协作待办与协作者回执"));
    const backHome = el("button", "oo-btn oo-btn-sm", "← 返回今日工作台");
    backHome.type = "button";
    backHome.addEventListener("click", () => {
      state._wbSubView = "home";
      render();
    });
    ibHead.appendChild(backHome);
    wrap.appendChild(ibHead);
    if (typeof renderRepliesSection === "function") renderRepliesSection(wrap, card);
    if (typeof renderInboxSection === "function") renderInboxSection(wrap, card);
    return wrap;
  }

  // Fallback compact header when host hides session bar (e.g., standalone embedded role card)
  if (state.hideSessionBar || !Array.isArray(state.sessions) || state.sessions.length === 0) {
    const miniHead = el("div", "oo-wb-mini-head");
    const miniLeft = el("div", "oo-actions oo-actions-inline");
    miniLeft.appendChild(
      el("strong", "", `${d.world_display_name || p.ontology_label || card.ontology} · ${(p.role && p.role.display_name) || card.title}`)
    );
    const actorObj = card.actor || {};
    if (actorObj.rls_tags && Object.keys(actorObj.rls_tags).length > 0) {
      const rlMap = actorObj.rls_labels && typeof actorObj.rls_labels === "object" ? actorObj.rls_labels : {};
      const rvlMap = actorObj.rls_value_labels && typeof actorObj.rls_value_labels === "object" ? actorObj.rls_value_labels : {};
      const scopeTxt = Object.entries(actorObj.rls_tags)
        .map(([k, v]) => `${formatFieldLabel(k, rlMap[k] || "")}：${rvlMap[k] || formatStatus(v)}`)
        .join("，");
      miniLeft.appendChild(el("span", "oo-badge", `数据范围：${scopeTxt}`));
    }
    miniHead.appendChild(miniLeft);
    const mActs = el("div", "oo-actions oo-actions-inline");
    const managedPubRoles = Array.isArray(p.role && p.role.managed_public_roles) ? p.role.managed_public_roles : [];
    if (managedPubRoles.length > 0 && typeof onToggleStaffQueue === "function") {
      const waitingTotal = managedPubRoles.reduce((acc, m) => acc + (Number(m && m.waiting_count) || 0), 0);
      const qOpen = Boolean(state._staffQueue && state._staffQueue.open);
      const qLbl = qOpen ? "收起接待" : waitingTotal > 0 ? `💬 接待队列 (${waitingTotal})` : "💬 接待队列";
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
    refBtn.addEventListener("click", () =>
      invokeServerTool("get_role_handbook", { session_id: sid }, "正在刷新工作台...", { replaceTop: true })
    );
    mActs.appendChild(refBtn);
    miniHead.appendChild(mActs);
    wrap.appendChild(miniHead);
  }

  // 1. Top Area: Empty-World Onboarding Guide Card OR Ledger KPI Metric Strip
  if (d.onboarding) {
    const ob = el("div", "oo-wb-onboarding");
    ob.setAttribute("data-oo-wb-onboarding", "1");
    ob.appendChild(el("div", "oo-wb-onboarding-title", `🚀 ${d.onboarding.title || "首次启用引导"}`));
    if (d.onboarding.subtitle) ob.appendChild(el("div", "oo-wb-onboarding-sub", d.onboarding.subtitle));
    const obActs = el("div", "oo-actions oo-actions-inline");
    for (const act of d.onboarding.actions || []) {
      const isDanger = act.style === "danger";
      const btn = el(
        "button",
        isDanger ? "oo-btn oo-btn-danger" : "oo-btn oo-btn-primary",
        `${isDanger ? "⚠" : "⚡"} ${act.label || formatActionLabel(act.name, act.description)}`
      );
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
      if (k.subtitle) kCard.appendChild(el("div", "oo-wb-kpi-sub", k.subtitle));
      if (hasTarget) {
        kCard.addEventListener("click", () => {
          const hasWhere = k.where && typeof k.where === "object" && Object.keys(k.where).length > 0;
          invokeServerTool(
            "query_objects",
            {
              session_id: sid,
              entity: k.entity,
              ...(hasWhere ? { where: k.where, limit: 1 } : { limit: 20, view_mode: "table" }),
            },
            `正在查看「${k.entity_label || k.entity}」...`
          );
        });
      }
      strip.appendChild(kCard);
    }
    wrap.appendChild(strip);
  }

  // 2. Central Workspace Header: "此刻待处理" + Global Primary Creation Actions + Compact Readonly Query Menu
  const queues = Array.isArray(d.active_queues) ? d.active_queues : [];
  const primaryActions = Array.isArray(d.primary_actions) ? d.primary_actions : [];
  const otherWrites = Array.isArray(d.other_write_actions) ? d.other_write_actions : [];
  const secReadonly = Array.isArray(d.secondary_readonly) ? d.secondary_readonly : [];

  const qHead = el("div", "oo-wb-section-head");
  const qTitleWrap = el("div", "oo-wb-section-title-wrap");
  qTitleWrap.appendChild(el("span", "oo-wb-section-title", "⚡ 此刻待处理"));
  qTitleWrap.appendChild(
    el(
      "span",
      d.total_live_docs > 0 ? "oo-pill oo-pill-warn" : "oo-pill oo-pill-ok",
      d.total_live_docs > 0 ? `${d.total_live_docs} 笔进行中单据` : "已全部清零"
    )
  );
  qHead.appendChild(qTitleWrap);

  const globalBar = el("div", "oo-actions oo-actions-inline oo-wb-global-actions");
  globalBar.setAttribute("data-oo-wb-primary-actions", "1");
  // When onboarding is already showing bootstrap actions, keep primary actions compact without repeating the exact same buttons
  const onboardingNames = new Set(((d.onboarding && d.onboarding.actions) || []).map((a) => a.name));
  const visiblePrimary = primaryActions.filter((a) => !onboardingNames.has(a.name));
  for (const act of visiblePrimary.slice(0, 4)) {
    const isDanger = act.style === "danger";
    const btn = el(
      "button",
      "oo-btn oo-btn-sm " + (isDanger ? "oo-btn-danger" : "oo-btn-primary"),
      `${isDanger ? "⚠" : "+"} ${act.label || formatActionLabel(act.name, act.description)}`
    );
    btn.type = "button";
    btn.setAttribute("data-oo-primary-action", act.name || "");
    btn.title = act.description || act.name || "";
    btn.addEventListener("click", () => dispatchGlobalAction(act, sid, { invokeServerTool, executeWriteAction }));
    globalBar.appendChild(btn);
  }
  const extraToolsCount = Math.max(0, visiblePrimary.length - 4) + otherWrites.length + secReadonly.length;
  if (extraToolsCount > 0) {
    const moreBtn = el("button", "oo-btn oo-btn-sm", state._wbToolsOpen ? "收起更多 ▴" : `🔍 更多查询/工具 (${extraToolsCount}) ▾`);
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
      const btn = el(
        "button",
        "oo-btn oo-btn-sm " + (isDanger ? "oo-btn-danger" : ""),
        `${isDanger ? "⚠" : "⚡"} ${act.label || formatActionLabel(act.name, act.description)}`
      );
      btn.type = "button";
      btn.addEventListener("click", () => dispatchGlobalAction(act, sid, { invokeServerTool, executeWriteAction }));
      toolsDrawer.appendChild(btn);
    }
    for (const ro of secReadonly) {
      const tName = `${ro.service}.${ro.operation}`;
      const lbl = ro.display_label || formatActionLabel(tName, ro.description);
      const btn = el("button", "oo-btn oo-btn-sm", `🔍 ${lbl}`);
      btn.type = "button";
      btn.addEventListener("click", () => {
        const schema = ro.input_schema;
        const propCount = schema && schema.properties ? Object.keys(schema.properties).length : 0;
        const { service, operation } = splitServiceTarget(tName);
        invokeServerTool(
          "call_readonly_service",
          { session_id: sid, service, operation, params: {}, form_only: propCount > 0 },
          propCount > 0 ? `正在打开「${lbl}」查询表单...` : `正在查询「${lbl}」...`
        );
      });
      toolsDrawer.appendChild(btn);
    }
    wrap.appendChild(toolsDrawer);
  }

  // 3. Active Document Queues with Action-in-Row
  const qBox = el("div", "oo-wb-queues");
  qBox.setAttribute("data-oo-wb-queues", "1");
  if (queues.length === 0) {
    const emptyQ = el("div", "oo-wb-empty-queue");
    emptyQ.appendChild(
      el(
        "div",
        "oo-kv",
        d.onboarding
          ? "完成上方首次初始化后，进行中的日常单据将自动汇总在此，并可直接行尾一键推进。"
          : "✨ 此刻暂无进行中的待处理单据；可通过右上角发起新业务，或从左侧导航查看全部台账与配置。"
      )
    );
    qBox.appendChild(emptyQ);
  } else {
    if (
      state._wbActiveQueueSessionId !== sid ||
      !state._wbActiveQueueEntity ||
      !queues.some((q) => q.entity === state._wbActiveQueueEntity)
    ) {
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
    for (const c of cols) trH.appendChild(el("th", "", c.label || c.name));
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
        if (!pkStr) return;
        invokeServerTool(
          "query_objects",
          { session_id: sid, entity: activeQ.entity, where: { [pkField]: pkVal }, limit: 1 },
          `正在查看 ${pkStr} 详情...`
        );
      });
      for (const c of cols) {
        const rawV = row[c.name];
        const mappedRef = refLabels[c.name] && rawV !== null && rawV !== undefined ? refLabels[c.name][String(rawV)] : null;
        const txt = mappedRef
          ? mappedRef
          : c.choice_labels && rawV !== null && rawV !== undefined && c.choice_labels[String(rawV)]
            ? String(c.choice_labels[String(rawV)])
            : ENUM_VALUE_FIELDS.has(c.name) && typeof rawV === "string"
              ? formatStatus(rawV, stateLabels)
              : formatValue(rawV, c.name, c.label || "");
        const td = el("td", txt.length > 12 ? "oo-cell-wrap" : "");
        const pillCls = !mappedRef ? semanticPillClass(c.name, rawV) : "";
        if (pillCls) td.appendChild(el("span", pillCls, txt));
        else td.textContent = txt;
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
      allBtn.addEventListener("click", () =>
        invokeServerTool(
          "query_objects",
          { session_id: sid, entity: activeQ.entity, limit: 20, view_mode: "table" },
          `正在加载全部 ${activeQ.entity_label}...`
        )
      );
      foot.appendChild(allBtn);
      qBox.appendChild(foot);
    }
  }
  wrap.appendChild(qBox);

  // 4. Compact Incoming Replies & WorkItem Alerts (only when non-empty so home stays calm!)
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
