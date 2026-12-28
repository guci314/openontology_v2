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

export function createSocietyCallbacks({ state, bridge, extractToolPayload, applyToolResult, render }) {
  const ensureUi = () => {
    if (!state._societyUi) {
      state._societyUi = {
        tab: "directory",
        query: "",
        category: "",
        selectedIds: [],
        displayName: "",
        instanceId: "",
        targetCategory: "",
        lastCreated: null,
      };
    }
    return state._societyUi;
  };

  const loadSociety = async () => {
    if (!bridge || typeof bridge.callServerTool !== "function") return;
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
      state._societyLoading = false;
      if (res.error) {
        state._societyError = res.error.message || "无法加载虚拟社会总览";
      } else {
        const d = res.data || {};
        if (d.society) state.societyOverview = d.society;
        if (Array.isArray(d.sessions)) state.sessions = d.sessions;
      }
    } catch (err) {
      state._societyLoading = false;
      state._societyError = (err && err.message) || "无法加载虚拟社会总览";
    }
    render();
  };

  const loadRegistry = async () => {
    if (!bridge || typeof bridge.callServerTool !== "function") return;
    const ui = ensureUi();
    state._societyRegLoading = true;
    state._societyError = "";
    render();
    try {
      const args = { op: "list_ontology_registry", ui_initiated: true };
      if (ui.query && ui.query.trim()) args.query = ui.query.trim();
      if (ui.category) args.category = ui.category;
      const res = extractToolPayload(await bridge.callServerTool({ name: "world_ops", arguments: args }));
      state._societyRegLoading = false;
      if (res.error) {
        state._societyError = res.error.message || "无法加载本体论注册表";
      } else {
        state._societyRegistry = Array.isArray(res.data && res.data.entries) ? res.data.entries : [];
      }
    } catch (err) {
      state._societyRegLoading = false;
      state._societyError = (err && err.message) || "无法加载本体论注册表";
    }
    render();
  };

  const instantiateWorld = async () => {
    if (!bridge || typeof bridge.callServerTool !== "function") return;
    const ui = ensureUi();
    if (!Array.isArray(ui.selectedIds) || ui.selectedIds.length === 0) {
      state._societyError = "请至少勾选 1 个本体论蓝图后再实例化";
      render();
      return;
    }
    state._societySubmitting = true;
    state._societyError = "";
    ui.lastCreated = null;
    render();
    try {
      const args = {
        op: "instantiate_world",
        ontology_ids: [...ui.selectedIds],
        ui_initiated: true,
      };
      if (ui.displayName && ui.displayName.trim()) args.display_name = ui.displayName.trim();
      if (ui.instanceId && ui.instanceId.trim()) args.instance_id = ui.instanceId.trim();
      if (ui.targetCategory) args.category = ui.targetCategory;
      const res = extractToolPayload(await bridge.callServerTool({ name: "world_ops", arguments: args }));
      state._societySubmitting = false;
      if (res.error) {
        state._societyError = res.error.message || "实例化世界模型失败";
      } else {
        const d = res.data || {};
        if (d.society) state.societyOverview = d.society;
        if (Array.isArray(d.sessions)) state.sessions = d.sessions;
        ui.lastCreated = d.world || null;
        ui.displayName = "";
        ui.instanceId = "";
        ui.selectedIds = [];
      }
    } catch (err) {
      state._societySubmitting = false;
      state._societyError = (err && err.message) || "实例化世界模型失败";
    }
    render();
  };

  const openWorld = async ({ instance_id = "", world_uri = "", role = "", actor_id = "" } = {}) => {
    if (!bridge || typeof bridge.callServerTool !== "function") return;
    state._societyLoading = true;
    state._societyError = "";
    render();
    try {
      const args = { op: "open_society_world", ui_initiated: true };
      if (instance_id) args.instance_id = instance_id;
      if (world_uri) args.world_uri = world_uri;
      if (role) args.role = role;
      if (actor_id) args.actor_id = actor_id;
      const rawRes = await bridge.callServerTool({ name: "world_ops", arguments: args });
      const parsed = extractToolPayload(rawRes);
      state._societyLoading = false;
      if (parsed.error) {
        state._societyError = parsed.error.message || "无法进入该世界工作台";
        render();
        return;
      }
      state._societyOpen = false;
      state._bindingsOpen = false;
      state.history = [];
      applyToolResult(rawRes);
    } catch (err) {
      state._societyLoading = false;
      state._societyError = (err && err.message) || "无法进入该世界工作台";
      render();
    }
  };

  return { ensureUi, loadSociety, loadRegistry, instantiateWorld, openWorld };
}

function renderWorldCard(el, w, { icon, openLabel, onOpen }) {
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
  if (Array.isArray(w.roles) && w.roles.length > 0) {
    metaParts.push(`岗位：${w.roles.map((r) => r.label || r.name).join(" / ")}`);
  }
  if (metaParts.length > 0) {
    card.appendChild(el("div", "oo-kv", metaParts.join(" · ")));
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
  card.appendChild(acts);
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
      state._societyError = "";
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
  }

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
            })
          );
        }
        body.appendChild(instGrid);
      }
    }
  } else if (ui.tab === "instantiate") {
    if (ui.lastCreated) {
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
      const selLabels = ui.selectedIds.map((id) => labelById.get(id) || id);
      const selSummary =
        ui.selectedIds.length === 0
          ? "尚未勾选本体论（请在上方勾选 1 个或多个）"
          : `已选 ${ui.selectedIds.length} 个本体论：${selLabels.join(" + ")}${ui.selectedIds.length > 1 ? "（将执行多本体组合冲突校验）" : ""}`;
      body.appendChild(el("div", "oo-kv oo-soc-sel-bar", selSummary));

      const formGrid = el("div", "oo-soc-form-grid");
      const nameWrap = el("label", "oo-soc-field");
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

      const catWrap = el("label", "oo-soc-field");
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
      subBtn.addEventListener("click", () => cbs.instantiateWorld());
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
        top.appendChild(el("span", "oo-binding-name", `${b.bound_display_name || b.bound_world_uri} → ${b.host_world_uri}`));
        const st = STATUS_ZH[b.status] || { text: b.status || "", cls: "oo-pill" };
        top.appendChild(el("span", st.cls, st.text));
        info.appendChild(top);
        const parts = [`插槽：${b.slot_name}`];
        if (b.contract_ref) parts.push(`契约单号：${b.contract_ref}`);
        if (b.revoked_reason) parts.push(`解除原因：${b.revoked_reason}`);
        info.appendChild(el("div", "oo-kv", parts.join(" · ")));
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
        info.appendChild(
          el("div", "oo-binding-name", `${r.bound_world_uri} ✕ ${r.host_world_uri}（${r.slot_name}）`)
        );
        info.appendChild(
          el("div", "oo-kv", `发起方：${r.revoked_by || "-"} · 原因：${r.reason || "-"} · 时间：${r.revoked_at || "-"}`)
        );
        row.appendChild(info);
        body.appendChild(row);
      }
    }
  }

  function renderNow() {
    if (typeof cbs.onLocalRender === "function") cbs.onLocalRender();
  }

  wrap.appendChild(body);
  return wrap;
}
