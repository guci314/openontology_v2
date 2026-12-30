/**
 * Generic Fractal WorldBinding Slot Panel (RFC-0010, 100% Domain-Agnostic).
 *
 * Groups bindings cleanly along the Three-Interface metamodel:
 * - Inward membership (Role / Organ slots inside this sovereignty boundary)
 * - Downward dependencies (Service / Agent / Event slots across boundaries)
 * Honors backend `can_manage` capability so non-admin roles see a clean read-only view.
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
  human: { icon: "👤", label: "本地终端" },
  object: { icon: "⚙", label: "服务对象" },
  remote: { icon: "🔗", label: "外部系统" },
};

const STATUS_LABELS = {
  active: { text: "生效中", cls: "oo-pill oo-pill-ok" },
  pending: { text: "待确认", cls: "oo-pill oo-pill-warn" },
  suspended: { text: "已暂停", cls: "oo-pill oo-pill-warn" },
  revoked: { text: "已解除", cls: "oo-pill oo-pill-err" },
};

export function createBindingsCallbacks({ state, bridge, extractToolPayload, invokeServerTool, render }) {
  const loadBindings = async () => {
    if (!state.activeSessionId || !bridge || typeof bridge.callServerTool !== "function") return;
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
  const closeBindings = () => {
    state._bindingsOpen = false;
    if (state._bindingsDirty && state.activeSessionId && state.currentCard && state.currentCard.card_type === "role") {
      state._bindingsDirty = false;
      return invokeServerTool("get_role_handbook", { session_id: state.activeSessionId }, "正在刷新岗位工作台...", { replaceTop: true });
    }
    render();
  };
  return { loadBindings, mutateBinding, closeBindings };
}

export function renderBindingsPanel(el, state, { onRefresh, onSuspend, onRevoke, onAccept, onClose }) {
  const wrap = el("div", "oo-bindings-drawer");
  wrap.setAttribute("data-oo-bindings-panel", "1");

  const data = state._bindingsData;
  const canManage = data && data.can_manage !== undefined ? Boolean(data.can_manage) : true;

  const head = el("div", "oo-bindings-head");
  const titleWrap = el("div", "oo-bindings-title-wrap");
  titleWrap.appendChild(el("strong", "", "🔗 槽位与在岗绑定管理"));
  titleWrap.appendChild(
    el(
      "span",
      "oo-kv",
      canManage
        ? "查看并管理本世界的对内进驻与对下外部依赖，解除绑定后权限立即失效"
        : "当前岗位为只读视角，如需解聘或离岗请使用业务办理功能，或由系统管理员操作"
    )
  );
  head.appendChild(titleWrap);

  const controls = el("div", "oo-actions oo-actions-inline");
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
