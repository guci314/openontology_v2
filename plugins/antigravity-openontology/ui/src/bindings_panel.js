/**
 * Generic Fractal WorldBinding Slot Panel (RFC-0010 / RFC-0013, 100% Domain-Agnostic).
 *
 * Groups bindings cleanly along the Three-Interface metamodel:
 * - Inward membership (Role / Organ slots inside this sovereignty boundary)
 * - Downward dependencies (Service / Agent / Event slots across boundaries)
 * Honors backend `can_manage` capability so non-admin roles see a clean read-only view,
 * and allows administrators to bind external autonomous agents & issue short-lived RoleLeases.
 */

const SLOT_KIND_LABELS = {
  role: "对内进驻 · 内部岗位",
  organ: "对内进驻 · 内部协同终端",
  service: "对下依赖 · 外部服务接口",
  agent: "对下依赖 · 外部黑盒协作者",
  event: "对下依赖 · 外部事件订阅",
};

const SLOT_ORDER = ["role", "organ", "service", "agent", "event"];

const BOUND_KIND_BADGES = {
  ontology: { icon: "🌐", label: "本体世界" },
  pooled_ontology: { icon: "🌐", label: "联邦主体" },
  agent: { icon: "🤖", label: "数字员工" },
  human: { icon: "👤", label: "本地人工账号" },
  object: { icon: "⚙", label: "服务对象" },
  remote: { icon: "🔗", label: "外部系统" },
};

const STATUS_LABELS = {
  active: { text: "生效中", cls: "oo-pill oo-pill-ok" },
  pending: { text: "待确认", cls: "oo-pill oo-pill-warn" },
  suspended: { text: "已暂停", cls: "oo-pill oo-pill-warn" },
  revoked: { text: "已解除", cls: "oo-pill oo-pill-err" },
};

export function parseRlsTagsInput(raw) {
  const txt = String(raw || "").trim();
  if (!txt) return { ok: true, tags: {} };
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
  if (!val) return Promise.resolve(false);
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
      if (typeof ta.select === "function") ta.select();
      const ok = typeof targetDoc.execCommand === "function" ? Boolean(targetDoc.execCommand("copy")) : false;
      ta.remove();
      return Promise.resolve(ok);
    }
  } catch (_) {}
  return Promise.resolve(false);
}

export function createBindingsCallbacks({ state, bridge, extractToolPayload, invokeServerTool, render }) {
  const loadBindings = async (opts = {}) => {
    if (!state.activeSessionId || !bridge || typeof bridge.callServerTool !== "function") return;
    if (!opts || !opts.preserveIssuedLease) {
      state._issuedAgentLease = null;
    }
    state._bindingsLoading = true;
    state._bindingsError = "";
    render();
    try {
      const res = extractToolPayload(
        await bridge.callServerTool({
          name: "world_ops",
          arguments: { session_id: state.activeSessionId, op: "list_bindings", include_disabled: true, ui_initiated: true },
        })
      );
      state._bindingsLoading = false;
      if (res.error) state._bindingsError = res.error.message || "无法读取绑定清单";
      else state._bindingsData = res.data || { bindings: [] };
    } catch (err) {
      state._bindingsLoading = false;
      state._bindingsError = (err && err.message) || "无法读取绑定清单";
    }
    render();
  };

  const mutateBinding = async (opName, b) => {
    if (!state.activeSessionId || !bridge || typeof bridge.callServerTool !== "function") return;
    const res = extractToolPayload(
      await bridge.callServerTool({
        name: "world_ops",
        arguments: { session_id: state.activeSessionId, op: opName, binding_id: b.binding_id, ui_initiated: true },
      })
    );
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
    if (!state.activeSessionId || !bridge || typeof bridge.callServerTool !== "function") return;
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
        ui_initiated: true,
      };
      if (payload.rls_tags && Object.keys(payload.rls_tags).length > 0) args.rls_tags = payload.rls_tags;
      if (payload.a2a_endpoint) args.a2a_endpoint = payload.a2a_endpoint;
      if (payload.bound_world_uri) args.bound_world_uri = payload.bound_world_uri;

      const res = extractToolPayload(
        await bridge.callServerTool({
          name: "world_ops",
          arguments: args,
        })
      );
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
      state._bindAgentError = (err && err.message) || "外部智能体绑定与租约签发失败";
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
    if (!state.activeSessionId || !bridge || typeof bridge.callServerTool !== "function") return;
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
      ui_initiated: true,
    };
    if (targetMode === "sandbox") openArgs.sandbox_peer_session_id = prevSid;
    await invokeServerTool("open_session", openArgs, "正在切换至「系统管理员（槽位与租约管理）」...");
    try {
      const lres = extractToolPayload(await bridge.callServerTool({ name: "list_active_sessions", arguments: {} }));
      if (lres.sessions) state.sessions = lres.sessions;
      if (lres.data && lres.data.switcher_mode) state.switcherMode = lres.data.switcher_mode;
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
    closeBindings,
  };
}

function renderIssuedLeaseCard(el, lease, { onDismiss }) {
  const card = el("div", "oo-issued-lease-card");
  card.setAttribute("data-oo-issued-lease-card", "1");

  const top = el("div", "oo-issued-lease-head");
  top.appendChild(el("strong", "", "🔑 短期岗位租约已签发（明文令牌仅此显示一次）"));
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

  const copyBtn = el("button", "oo-btn oo-btn-primary", "📋 复制令牌");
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
    `到期时间：${lease.expires_at || ""}`,
  ];
  if (lease.a2a_endpoint) metaLines.push(`A2A 回调：${lease.a2a_endpoint}`);
  if (lease.rls_tags && Object.keys(lease.rls_tags).length > 0) {
    metaLines.push(
      `数据范围：${Object.entries(lease.rls_tags)
        .map(([k, v]) => `${k}=${v}`)
        .join(" / ")}`
    );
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
  head.appendChild(
    el(
      "span",
      "oo-kv",
      allowLoopback
        ? "当前宿主机已开启本地回环白名单，支持本机桥接地址（如 127.0.0.1）与公网 HTTPS 地址"
        : "默认启用 SSRF 防护，仅接受合法公网 HTTPS/HTTP 回调地址（本地桥接需在宿主机开启 OO_ALLOW_LOOPBACK_A2A=1）"
    )
  );
  form.appendChild(head);

  const grid = el("div", "oo-bind-agent-grid");

  // 1. 目标内部岗位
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
      if (draft.role_name === r.name) opt.selected = true;
      roleSel.appendChild(opt);
    }
  }
  roleField.appendChild(roleSel);
  grid.appendChild(roleField);

  // 2. 外部智能体名称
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

  // 3. 数据范围隔离标签（可选）
  const rlsField = el("label", "oo-bind-field");
  rlsField.appendChild(el("span", "oo-bind-label", "数据范围隔离标签（可选）"));
  const rlsInput = el("input", "oo-input");
  rlsInput.type = "text";
  rlsInput.placeholder = "如 perspective=ux（多对请用逗号分隔）";
  rlsInput.value = draft.rls_tags || "";
  rlsInput.setAttribute("data-oo-bind-field", "rls_tags");
  rlsField.appendChild(rlsInput);
  grid.appendChild(rlsField);

  // 4. A2A 派单回调地址（可选）
  const epField = el("label", "oo-bind-field");
  epField.appendChild(el("span", "oo-bind-label", "A2A 派单回调地址（可选）"));
  const epInput = el("input", "oo-input");
  epInput.type = "text";
  epInput.placeholder = "https://... 或本地桥接 http://127.0.0.1:18890/a2a";
  epInput.value = draft.a2a_endpoint || "";
  epInput.setAttribute("data-oo-bind-field", "a2a_endpoint");
  epField.appendChild(epInput);
  grid.appendChild(epField);

  // 5. 租约有效期（秒）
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
  const submitBtn = el(
    "button",
    "oo-btn oo-btn-primary",
    state._bindAgentSubmitting ? "正在签发短期租约..." : "签发短期岗位租约并绑定"
  );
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
      ttl_seconds: ttlRaw,
    };

    if (!roleVal) {
      state._bindAgentError = "请选择目标内部岗位";
      if (onCancel) onCancel({ keepOpen: true });
      return;
    }
    if (!nameVal) {
      state._bindAgentError = "请填写外部智能体名称";
      if (onCancel) onCancel({ keepOpen: true });
      return;
    }
    const parsedRls = parseRlsTagsInput(rlsRaw);
    if (!parsedRls.ok) {
      state._bindAgentError = parsedRls.error;
      if (onCancel) onCancel({ keepOpen: true });
      return;
    }
    const ttlNum = Number(ttlRaw);
    if (!Number.isInteger(ttlNum) || ttlNum < 1 || ttlNum > 86400) {
      state._bindAgentError = "租约有效期须为 1 至 86400 之间的整数秒";
      if (onCancel) onCancel({ keepOpen: true });
      return;
    }
    if (onSubmit) {
      onSubmit({
        role_name: roleVal,
        display_name: nameVal,
        rls_tags: parsedRls.tags,
        a2a_endpoint: epVal,
        ttl_seconds: ttlNum,
      });
    }
  });

  return form;
}

export function renderBindingsPanel(
  el,
  state,
  {
    onRefresh,
    onSuspend,
    onRevoke,
    onAccept,
    onClose,
    onToggleBindAgentForm,
    onBindExternalAgent,
    onDismissIssuedLease,
    onSwitchToAdmin,
    onRender,
  }
) {
  const wrap = el("div", "oo-bindings-drawer");
  wrap.setAttribute("data-oo-bindings-panel", "1");

  const data = state._bindingsData;
  const canManage = data && data.can_manage !== undefined ? Boolean(data.can_manage) : true;
  const canSwitchAdmin = Boolean(!canManage && data && data.can_switch_admin && typeof onSwitchToAdmin === "function");

  const head = el("div", "oo-bindings-head");
  const titleWrap = el("div", "oo-bindings-title-wrap");
  titleWrap.appendChild(el("strong", "", "🔗 槽位与在岗绑定管理"));
  titleWrap.appendChild(
    el(
      "span",
      "oo-kv",
      canManage
        ? "查看并管理本世界的对内进驻与对下外部依赖，支持外部智能体租约进驻，解除绑定后权限立即失效"
        : "当前岗位为只读视角，如需解聘、绑定外部智能体或签发租约，请切换至系统管理员操作"
    )
  );
  head.appendChild(titleWrap);

  const controls = el("div", "oo-actions oo-actions-inline");
  if (canSwitchAdmin) {
    const swAdmBtn = el("button", "oo-btn oo-btn-primary", "🛡 切至系统管理员操作");
    swAdmBtn.type = "button";
    swAdmBtn.setAttribute("data-oo-switch-admin-bindings", "1");
    swAdmBtn.addEventListener("click", () => onSwitchToAdmin());
    controls.appendChild(swAdmBtn);
  }
  if (canManage && typeof onToggleBindAgentForm === "function") {
    const addAgentBtn = el(
      "button",
      state._bindAgentFormOpen ? "oo-btn" : "oo-btn oo-btn-primary",
      state._bindAgentFormOpen ? "收起绑定表单" : "+ 绑定外部智能体"
    );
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
    wrap.appendChild(
      renderIssuedLeaseCard(el, state._issuedAgentLease, {
        onDismiss: () => onDismissIssuedLease && onDismissIssuedLease(),
      })
    );
  }

  if (canManage && state._bindAgentFormOpen) {
    wrap.appendChild(
      renderBindAgentForm(el, state, data || {}, {
        onSubmit: (payload) => onBindExternalAgent && onBindExternalAgent(payload),
        onCancel: (opts) => {
          if (opts && opts.keepOpen) {
            if (onRender) onRender();
            return;
          }
          if (onToggleBindAgentForm) onToggleBindAgentForm();
        },
      })
    );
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

  const grouped = new Map();
  for (const b of items) {
    const k = String(b.slot_kind || "role");
    if (!grouped.has(k)) grouped.set(k, []);
    grouped.get(k).push(b);
  }
  const orderedKinds = [
    ...SLOT_ORDER.filter((k) => grouped.has(k)),
    ...Array.from(grouped.keys()).filter((k) => !SLOT_ORDER.includes(k)),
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
      if (b.contract_ref) metaParts.push(`契约单号：${b.contract_ref}`);
      if (b.rls_tags && Object.keys(b.rls_tags).length > 0) {
        metaParts.push(
          `数据范围：${Object.entries(b.rls_tags)
            .map(([rk, rv]) => `${rk}=${rv}`)
            .join(" / ")}`
        );
      }
      if (b.a2a_endpoint) metaParts.push(`A2A 回调：${b.a2a_endpoint}`);
      if (Number(b.active_lease_count || 0) > 0) metaParts.push(`有效租约：${Number(b.active_lease_count)}`);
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
