/**
 * Enterprise Dual-Memory Drawer (RFC-0014) integrated into the `? 岗位指引` drawer.
 *
 * Strictly XSS-safe (textContent only, zero innerHTML), theme-adaptive (light/dark WCAG),
 * and enforces surface/role isolation (public surface never displays EpisodeCases or write forms).
 */

const DOC_KIND_ZH = {
  policy: "制度规范",
  sop: "操作手册",
  playbook: "实操剧本",
  reference: "参考资料",
  faq: "公开问答",
};

const TIER_ZH = {
  L1_OPERATIONAL: "操作级",
  L2_CONSTITUTIONAL: "宪法级",
};

const OUTCOME_ZH = {
  ANTI_PATTERN: { text: "踩坑反例", cls: "oo-pill oo-pill-err" },
  PRECEDENT: { text: "正面判例", cls: "oo-pill oo-pill-ok" },
  OBSERVATION: { text: "边缘观察", cls: "oo-pill oo-pill-info" },
};

const DOC_STATUS_ZH = {
  DRAFT: { text: "草稿", cls: "oo-pill oo-pill-warn" },
  PUBLISHED: { text: "已生效", cls: "oo-pill oo-pill-ok" },
  SUPERSEDED: { text: "已废止", cls: "oo-pill" },
};

export function createMemoryCallbacks({ state, bridge, extractToolPayload, render }) {
  const ensureMemUi = () => {
    const sid = (state.currentCard && state.currentCard.session_id) || state.activeSessionId || "";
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
        submitting: false,
      };
    }
    return state._memoryUi;
  };

  const _callWorldOps = async (args) => {
    const sid = (state.currentCard && state.currentCard.session_id) || state.activeSessionId || "";
    if (!sid) throw new Error("当前缺少活跃工作台会话");
    const raw = await bridge.callServerTool({
      name: "world_ops",
      arguments: { session_id: sid, ...args, ui_initiated: true },
    });
    const parsed = extractToolPayload(raw);
    if (parsed.error) throw new Error(parsed.error.message || parsed.error.code || "请求失败");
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
        limit: 40,
      });
      ui.docsList = Array.isArray(data.docs) ? data.docs : [];
    } catch (err) {
      ui.docError = String((err && err.message) || err || "无法加载规范文档");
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
        doc_id_or_slug: String(docIdOrSlug || ""),
      });
      ui.activeDoc = data.doc || null;
    } catch (err) {
      ui.docError = String((err && err.message) || err || "无法读取规范全文");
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
        limit: 20,
      });
      ui.casesList = Array.isArray(data.cases) ? data.cases : [];
    } catch (err) {
      ui.caseError = String((err && err.message) || err || "无法加载历史判例");
    } finally {
      ui.casesLoading = false;
      render();
    }
  };

  const createDraftDoc = async () => {
    const ui = ensureMemUi();
    const sid = (state.currentCard && state.currentCard.session_id) || state.activeSessionId || "";
    if (!sid) return;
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
            mandatory_on_dock: Boolean(ui.draftMandatory),
          },
          ui_initiated: true,
        },
      });
      const parsed = extractToolPayload(raw);
      if (parsed.error) throw new Error(parsed.error.message || "创建规范草稿失败");
      ui.showDraftForm = false;
      ui.draftSlug = "";
      ui.draftTitle = "";
      ui.draftSummary = "";
      ui.draftContent = "";
      ui.includeDrafts = true;
      await loadDocs();
    } catch (err) {
      ui.docError = String((err && err.message) || err || "创建规范草稿失败");
    } finally {
      ui.submitting = false;
      render();
    }
  };

  const publishDoc = async (docId) => {
    const ui = ensureMemUi();
    const sid = (state.currentCard && state.currentCard.session_id) || state.activeSessionId || "";
    if (!sid || !docId) return;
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
          ui_initiated: true,
        },
      });
      const parsed = extractToolPayload(raw);
      if (parsed.error) throw new Error(parsed.error.message || "发布规范失败");
      ui.activeDoc = null;
      await loadDocs();
    } catch (err) {
      ui.docError = String((err && err.message) || err || "发布规范失败");
    } finally {
      ui.submitting = false;
      render();
    }
  };

  return { ensureMemUi, loadDocs, readDoc, loadCases, createDraftDoc, publishDoc, render };
}

export function renderMemorySopDrawer(el, state, memCbs, { onClose, isPublic = false } = {}) {
  const ui = memCbs.ensureMemUi();
  const sops = Array.isArray(state._activeRoleSops) ? state._activeRoleSops : [];
  const mem =
    (state._activeRoleMemory && typeof state._activeRoleMemory === "object" ? state._activeRoleMemory : null) ||
    (state.currentCard &&
      state.currentCard.payload &&
      state.currentCard.payload.role &&
      state.currentCard.payload.role.institutional_memory) ||
    {};
  const mandatoryDocs = Array.isArray(mem.mandatory_docs) ? mem.mandatory_docs : [];
  const indexDocs = Array.isArray(mem.available_docs_index) ? mem.available_docs_index : [];
  const cautionCases = isPublic ? [] : Array.isArray(mem.caution_cases) ? mem.caution_cases : [];
  const staleCount = Number(mem.stale_doc_count || 0);
  const perms = !isPublic && mem.permissions && typeof mem.permissions === "object" ? mem.permissions : {};

  if (isPublic && ui.tab === "cases") ui.tab = "docs";

  const wrap = el("div", "oo-card-wrap oo-sop-drawer oo-mem-drawer");
  wrap.setAttribute("data-oo-sop-drawer", "1");

  const head = el("div", "oo-head");
  head.appendChild(el("span", "oo-badge oo-badge-role", isPublic ? "📖 公开问答" : "📖 岗位指引与企业规范"));
  head.appendChild(
    el(
      "span",
      "oo-title",
      isPublic
        ? `公开指南（${indexDocs.length} 篇）`
        : `规程 ${sops.length} 项 · 规范 ${indexDocs.length} 篇${staleCount > 0 ? ` · 待复核 ${staleCount}` : ""}`
    )
  );
  const closeBtn = el("button", "oo-btn", "收起");
  closeBtn.type = "button";
  closeBtn.setAttribute("data-oo-sop-drawer-close", "1");
  closeBtn.addEventListener("click", () => onClose && onClose());
  head.appendChild(closeBtn);
  wrap.appendChild(head);

  // Tab strip
  const tabs = el("div", "oo-mem-tabs");
  const tabSpecs = isPublic
    ? [{ id: "docs", label: `公开指南（${indexDocs.length}）` }]
    : [
        { id: "sop", label: `岗位规程（${sops.length + mandatoryDocs.length}）` },
        { id: "docs", label: `企业规范库（${indexDocs.length}）` },
        { id: "cases", label: `历史判例${cautionCases.length > 0 ? `（⚠ ${cautionCases.length}）` : ""}` },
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

  // --- Tab 1: SOP + Mandatory Docs + Caution Cases ---
  if (ui.tab === "sop" && !isPublic) {
    if (sops.length === 0 && mandatoryDocs.length === 0 && cautionCases.length === 0) {
      body.appendChild(el("div", "oo-kv", "当前岗位暂无额外操作指引或必读规范。"));
    }
    for (const s of sops) {
      const box = el("div", "oo-item");
      const top = el("div", "oo-item-top");
      top.appendChild(el("strong", "", s.trigger || s.name || "操作指引"));
      box.appendChild(top);
      if (s.instructions) box.appendChild(el("div", "", s.instructions));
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
        if (desc) box.appendChild(el("div", "oo-kv", desc));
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
        if (c.lesson_learned) box.appendChild(el("div", "oo-kv", c.lesson_learned));
        body.appendChild(box);
      }
    }
  }

  // --- Tab 2: KnowledgeDoc Library & Reader ---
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
      slugIn.addEventListener("input", () => { ui.draftSlug = slugIn.value; });
      const titleIn = el("input", "oo-input");
      titleIn.type = "text";
      titleIn.placeholder = "规范文档标题";
      titleIn.value = ui.draftTitle;
      titleIn.addEventListener("input", () => { ui.draftTitle = titleIn.value; });
      const sumIn = el("input", "oo-input");
      sumIn.type = "text";
      sumIn.placeholder = "精炼摘要（上岗首屏投喂）";
      sumIn.value = ui.draftSummary;
      sumIn.addEventListener("input", () => { ui.draftSummary = sumIn.value; });
      const mdIn = el("textarea", "oo-input oo-mem-textarea");
      mdIn.rows = 4;
      mdIn.placeholder = "Markdown 正文内容...";
      mdIn.value = ui.draftContent;
      mdIn.addEventListener("input", () => { ui.draftContent = mdIn.value; });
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
        if (d.stale_warning) badges.appendChild(el("span", "oo-pill oo-pill-warn", "待复核"));
        top.appendChild(badges);
        row.appendChild(top);
        if (d.summary) row.appendChild(el("div", "oo-kv", d.summary));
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

  // --- Tab 3: Curated EpisodeCases (strictly hidden on public surface) ---
  if (ui.tab === "cases" && !isPublic) {
    if (ui.caseError) body.appendChild(el("div", "oo-kv oo-mem-err", ui.caseError));
    const bar = el("div", "oo-mem-toolbar");
    const cInp = el("input", "oo-input oo-mem-search");
    cInp.type = "text";
    cInp.placeholder = "搜索判例标题、情境或避坑教训...";
    cInp.value = ui.caseQuery || "";
    cInp.setAttribute("data-oo-mem-case-search", "1");
    cInp.addEventListener("input", () => { ui.caseQuery = cInp.value; });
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
      if (c.context_summary) box.appendChild(el("div", "oo-kv", `情境：${c.context_summary}`));
      if (c.decision_rationale) box.appendChild(el("div", "oo-kv", `依据：${c.decision_rationale}`));
      if (c.lesson_learned) box.appendChild(el("div", "", `教训与指引：${c.lesson_learned}`));
      body.appendChild(box);
    }
  }

  wrap.appendChild(body);
  return wrap;
}
