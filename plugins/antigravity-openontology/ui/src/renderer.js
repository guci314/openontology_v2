/**
 * OpenOntology M0 Native MCP App Renderer (SEP-1865 · 中文业务界面版).
 *
 * Pure DOM + host bridge abstraction (`bridge.callServerTool`, `bridge.sendMessage`)
 * so the exact same code runs inside Antigravity's isolated MCP App iframe AND
 * inside fast headless Node unit tests.
 */

import { buildModelFocusContext, buildQuickApproveButton, createFocusSyncManager, formatSandboxSyncDisplay, mountMailboxAssigneeList, renderPendingRemoteBar } from "./focus_sync.js";
import { createSwitcherCallbacks, recordRecentIdentity, renderIdentitySwitcher } from "./switcher.js";
import { createBindingsCallbacks, renderBindingsPanel } from "./bindings_panel.js";
import { createSocietyCallbacks, renderSocietyPanel } from "./society_panel.js";
import { createCounterChatCallbacks, renderCounterChatPanel, renderPublicRoleCounterSection, renderStaffReceptionDrawer } from "./counter_chat.js";
import { buildSchemaFormWithCtx } from "./schema_form.js";
import { renderServicePayloadWithCtx } from "./service_card.js";
import {
  createAttachmentInputWithCtx,
  isAttachmentRefObj,
  mountEntityPrintButton,
  mountTableExportImportBar,
  renderAttachmentChipWithCtx,
} from "./enterprise_tools.js";
import {
  attachTableScrollCue,
  clearStaleReadonlyResult,
  ingestRoleDashboardMeta,
  mountSituationLayout,
  renderEntityTableCreateButtons,
  renderRoleInboxSection,
  renderRoleRepliesSection,
  renderRowActionButtons,
  renderSituationHome,
  renderSopDrawer,
  resolveOutboxStatusPill,
  syncDashboardCache,
} from "./workbench_dashboard.js";
import { createMemoryCallbacks, renderMemorySopDrawer } from "./memory_drawer.js";
import {
  CARD_SCHEMA,
  CARD_TYPE_LABELS,
  COMMON_ENTITY_LABELS,
  COMMON_FIELD_LABELS,
  COUNT_FIELD_RE,
  CURRENCY_SYMBOLS,
  DECIMAL_STR_RE,
  DIFF_OP_LABELS,
  ENUM_VALUE_FIELDS,
  LONG_TEXT_FIELD_RE,
  MONEY_FIELD_RE,
  PHASE_LABELS,
  RATE_FIELD_RE,
  STATUS_LABELS,
  _formatScaledDecimal,
  _parseScaledDecimal,
  buildSyncMessage,
  entityKindIcon,
  extractToolPayload,
  filterRedundantAliasColumns,
  formatActionLabel,
  formatActorRole,
  formatEntityLabel,
  formatFieldLabel,
  formatRoleLabel,
  formatStatus,
  formatSubtitle,
  formatValue,
  groupEntitiesForRoleNav,
  inferSchemaFromParams,
  isHiddenNoiseField,
  orderedParamEntries,
  resolveArrayItemObjectSchema,
  resolveCurrencySymbol,
  resolvePropType,
  semanticPillClass,
  splitServiceTarget,
} from "./formatters.js";

export {
  CARD_SCHEMA,
  CARD_TYPE_LABELS,
  COMMON_ENTITY_LABELS,
  COMMON_FIELD_LABELS,
  DIFF_OP_LABELS,
  PHASE_LABELS,
  STATUS_LABELS,
  buildModelFocusContext,
  buildSyncMessage,
  extractToolPayload,
  formatActionLabel,
  formatActorRole,
  formatEntityLabel,
  formatFieldLabel,
  formatRoleLabel,
  formatStatus,
  formatSubtitle,
  formatValue,
  inferSchemaFromParams,
  orderedParamEntries,
  resolveArrayItemObjectSchema,
  resolvePropType,
  semanticPillClass,
};

export function createM0CardController({ root, doc, bridge }) {
  const documentRef = doc || root.ownerDocument || globalThis.document;
  const urlHasDebug = (() => {
    try {
      const loc = (documentRef && documentRef.defaultView && documentRef.defaultView.location) || globalThis.location;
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
    activeRelTabByKey: new Map(), dismissedReplies: new Set(), lastCommittedCard: null,
    focusSeq: 0, focusSeqBySession: {}, isFormDirty: false, pendingRemoteCard: null, hideSessionBar: false,
    showDebugJson: urlHasDebug,
    switcherMode: "directory", identityRoster: null, _switcherOpen: false, _switcherUi: null,
    societyOverview: null, _societyOpen: false, _societyUi: null, _societyRegistry: null,
  };
  let dirtyGuardHost = null;
  let bannerHost = null;
  function refreshBannerBar() {
    if (!bannerHost) return;
    clearNode(bannerHost);
    if (state.loadingText) bannerHost.appendChild(el("div", "oo-status-banner", state.loadingText));
    if (!state.banner) return;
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
      const reopenBtn = el("button", "oo-btn oo-btn-primary", "🔄 请助手重新打开此岗位会话");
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
    if (bannerHost && state.isFormDirty) refreshBannerBar();
    else render();
  }
  function refreshDirtyGuardBar() {
    if (!dirtyGuardHost) return;
    clearNode(dirtyGuardHost);
    if (!state.pendingRemoteCard) return;
    const bar = renderPendingRemoteBar(
      el,
      state,
      (c) => {
        if (typeof state.pendingRemoteFocusSeq === "number" && state.pendingRemoteFocusSeq > 0) {
          const psid = state.pendingRemoteSessionId || (c && c.session_id) || state.activeSessionId || "__default__";
          state.focusSeqBySession = state.focusSeqBySession || {};
          state.focusSeqBySession[psid] = Math.max(state.focusSeqBySession[psid] || 0, state.pendingRemoteFocusSeq);
          state.focusSeq = state.focusSeqBySession[psid];
        }
        state.pendingRemoteFocusSeq = 0;
        state.pendingRemoteSessionId = null;
        state.isFormDirty = false;
        state.pendingRemoteCard = null;
        pushCard(c);
      },
      () => { state.pendingRemoteCard = null; refreshDirtyGuardBar(); }
    );
    if (bar) dirtyGuardHost.appendChild(bar);
  }
  const focusSync = createFocusSyncManager({
    state, bridge, extractToolPayload, onApplyRemoteCard: (c) => pushCard(c), onPendingChange: refreshDirtyGuardBar,
  });

  function el(tag, className, text) {
    const node = documentRef.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function clearNode(node) {
    node.textContent = "";
    if (node.children && typeof node.children.length === "number") {
      while (node.firstChild) node.removeChild(node.firstChild);
    }
  }

  function isSessionExpiredError(err) {
    if (!err) return false;
    return err.code === "SESSION_NOT_FOUND" || /Unknown or (?:already )?closed M0 session_id/i.test(String(err.message || ""));
  }

  function _historyFrameKey(c) {
    if (!c) return "";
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
    if (!card || card.schema !== CARD_SCHEMA) return;
    const isCommittedService = card.card_type === "service" && card.payload?.phase === "committed";
    if (
      isCommittedService ||
      (card.card_type === "mailbox" && state.currentCard?.card_type === "mailbox")
    ) {
      state.writeGeneration = (state.writeGeneration || 0) + 1;
    }
    const prev = state.currentCard;
    // Always exit CounterChat / StaffReception overlay when navigating to a new card or switching session
    if (state._counterChat) state._counterChat.open = false;
    if (state._staffQueue) state._staffQueue.open = false;
    if (prev && prev.session_id && card.session_id && prev.session_id !== card.session_id) {
      // Cross-session switch always closes switcher/bindings drawers & isolates cross-world state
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
      // Role workbench & Mailbox home are root screens — always reset navigation stack
      state._lastSubmittedFormDraft = null;
      state.history = [];
    } else if (!replaceTop && prev && prev.card_id !== card.card_id) {
      const sameEntityDetail =
        prev.card_type === "entity" &&
        card.card_type === "entity" &&
        prev.payload?.view === "detail" &&
        card.payload?.view === "detail" &&
        prev.payload?.entity_type === card.payload?.entity_type &&
        String(prev.payload?.primary_key) === String(card.payload?.primary_key);
      // Table search/filter/sort/paging updates the table in-place instead of bloating Back/Breadcrumbs
      const sameEntityTable =
        prev.card_type === "entity" &&
        card.card_type === "entity" &&
        prev.payload?.view === "table" &&
        card.payload?.view === "table" &&
        prev.payload?.entity_type === card.payload?.entity_type;
      // Never stack ephemeral failed/preview/form frames behind a committed or next screen
      const prevPhase = prev.card_type === "service" ? (prev.payload?.phase || "") : "";
      const skipPrevEphemeral =
        prevPhase === "rejected" ||
        (isCommittedService && (prevPhase === "dry_run_preview" || prevPhase === "form")) ||
        (card.card_type === "service" && card.payload?.phase === "dry_run_preview" && prevPhase === "dry_run_preview");
      if (!sameEntityDetail && !sameEntityTable && !skipPrevEphemeral) {
        const prevKey = _historyFrameKey(prev);
        const dupIdx = prevKey ? state.history.findIndex((h) => _historyFrameKey(h) === prevKey) : -1;
        if (dupIdx >= 0) {
          state.history = state.history.slice(0, dupIdx);
        }
        state.history.push({ ...prev, _ooWriteGen: prev._ooWriteGen ?? (state.writeGeneration || 0) });
      }
    }
    // After any committed write, purge expired dry_run_preview / rejected / form frames so user cannot replay them
    if (isCommittedService) {
      state.history = state.history.filter(
        (h) => !(h.card_type === "service" && (h.payload?.phase === "dry_run_preview" || h.payload?.phase === "rejected" || h.payload?.phase === "form"))
      );
    }
    // Deduplicate if the incoming card already exists earlier in history (avoid A -> B -> A -> B loops)
    const curKey = _historyFrameKey(card);
    if (curKey && state.history.length > 0) {
      const existingIdx = state.history.findIndex((h) => _historyFrameKey(h) === curKey);
      if (existingIdx >= 0) {
        state.history = state.history.slice(0, existingIdx);
      }
    }
    // Keep breadcrumb stack bounded while preserving root home screen at index 0
    if (state.history.length > 8) {
      state.history = [state.history[0], ...state.history.slice(-7)];
    }
    state.currentCard = { ...card, _ooWriteGen: state.writeGeneration || 0 };
    state.isFormDirty = false;
    state.pendingRemoteCard = null;
    if (card.session_id) state.activeSessionId = card.session_id;
    if (!keepBanner) state.banner = null;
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
    if (!opts.keepBanner) state.banner = null;
    if (bannerHost && state.isFormDirty) refreshBannerBar();
    else render();
    try {
      const res = await bridge.callServerTool({ name, arguments: args || {} });
      const parsed = extractToolPayload(res);
      state.loadingText = "";
      if (parsed.sessions) state.sessions = parsed.sessions;
      ingestRoleDashboardMeta(state, parsed);
      const seq = (parsed.data && parsed.data.focus_seq) || (res && res.structuredContent && res.structuredContent.focus_seq);
      if (typeof seq === "number" && seq > 0) {
        const resSid = (parsed.card && parsed.card.session_id) || (args && args.session_id) || state.activeSessionId || "__default__";
        state.focusSeqBySession = state.focusSeqBySession || {};
        state.focusSeqBySession[resSid] = Math.max(state.focusSeqBySession[resSid] || 0, seq);
        state.focusSeq = state.focusSeqBySession[resSid];
      }
      if (opts.silent) return parsed;
      if (parsed.card) {
        pushCard(parsed.card, {
          replaceTop: Boolean(opts.replaceTop),
          keepBanner: Boolean(opts.successToast),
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
            sessionExpired: true,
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
    // Retain locally typed draft values in memory ONLY across validation failure so masked fields
    // are not wiped to blank when server redacts params to '***'; cleared immediately on commit!
    state._lastSubmittedFormDraft = {
      sessionId: sid,
      action: String(action || ""),
      params: params && typeof params === "object" ? { ...params } : {},
    };
    if (!directCommit) {
      return invokeServerTool(
        "dry_run_action",
        { session_id: sid, action, params, form_only: false },
        `正在预演「${niceLabel}」...`
      );
    }
    // Step 1: Safe dry-run invariant check + anti-tamper hash computation
    const dryParsed = await invokeServerTool(
      "dry_run_action",
      { session_id: sid, action, params, form_only: false },
      `正在提交「${niceLabel}」...`,
      { silent: true }
    );
    if (!dryParsed) return null;
    if (dryParsed.error) {
      if (dryParsed.card) {
        pushCard(dryParsed.card);
      } else {
        setBanner(`操作未通过：${dryParsed.error.message}`, true);
      }
      return dryParsed;
    }
    const dryCard = dryParsed.card;
    const commitIntent =
      dryCard &&
      dryCard.payload &&
      dryCard.payload.phase === "dry_run_preview" &&
      Array.isArray(dryCard.interactions)
        ? dryCard.interactions.find((i) => i && String(i.id || "").startsWith("commit_") && i.execution)
        : null;
    if (!commitIntent) {
      // Fallback (e.g. rejected card or mock test returning bare {dry_run: true})
      if (dryCard) pushCard(dryCard);
      else render();
      return dryParsed;
    }

    // Step 2: Immediate hash-locked commit (zero extra click, 100% TOCTOU safety!)
    const commitParsed = await invokeServerTool(
      commitIntent.execution.tool,
      commitIntent.execution.params,
      `正在提交「${niceLabel}」...`,
      { silent: true }
    );
    if (!commitParsed) return null;
    if (commitParsed.error) {
      if (commitParsed.card) pushCard(commitParsed.card);
      else setBanner(`操作未通过：${commitParsed.error.message}`, true);
      return commitParsed;
    }
    state.writeGeneration = (state.writeGeneration || 0) + 1;
    state._lastSubmittedFormDraft = null;
    const committedCard = commitParsed.card;
    if (committedCard && committedCard.payload && committedCard.payload.phase === "committed") {
      state.lastCommittedCard = committedCard;
      const viewIntent = Array.isArray(committedCard.interactions)
        ? committedCard.interactions.find(
            (i) => i && String(i.id || "").startsWith("view_after_") && i.execution && i.execution.tool === "query_objects"
          )
        : null;
      const obList = Array.isArray(committedCard.payload?.staged_outbox) ? committedCard.payload.staged_outbox : [];
      const hasSyncReject = obList.some(
        (ob) => ob && ob.outbox_result && (ob.outbox_result.rejected || String(ob.outbox_result.outcome || "").startsWith("rejected"))
      );
      if (viewIntent && !hasSyncReject) {
        // Replace intermediate form card or refresh current entity detail cleanly
        const curIsForm = Boolean(state.currentCard && state.currentCard.card_type === "service" && state.currentCard.payload?.phase === "form");
        return invokeServerTool(
          "query_objects",
          viewIntent.execution.params,
          `正在刷新最新单据...`,
          {
            replaceTop: curIsForm,
            successToast: `✓ 「${niceLabel}」已提交生效`,
            auditCard: committedCard,
          }
        );
      }
      pushCard(committedCard);
      return commitParsed;
    }
    if (committedCard) pushCard(committedCard);
    else setBanner(`✓ 「${niceLabel}」已提交生效`, false, { okToast: true });
    return commitParsed;
  }

  async function refreshSessions() {
    const parsed = await invokeServerTool("list_active_sessions", {}, "正在刷新活跃业务会话...");
    if (parsed && parsed.sessions) {
      state.sessions = parsed.sessions;
      const sid =
        (state.currentCard && state.currentCard.session_id) ||
        state.activeSessionId ||
        (state.sessions[0] && state.sessions[0].session_id);
      if (sid && (!state.currentCard || state.currentCard.card_type === "role")) {
        await invokeServerTool("get_role_handbook", { session_id: sid }, "正在刷新岗位工作台与待办...");
      } else {
        render();
      }
    }
  }

  async function notifyChat(text) {
    if (!bridge || typeof bridge.sendMessage !== "function") return false;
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
    return buildSchemaFormWithCtx(
      {
        documentRef,
        root,
        state,
        el,
        invokeServerTool,
        executeWriteAction,
        renderAttachmentInput: (attOpts) =>
          createAttachmentInputWithCtx({ documentRef, root, state, el, bridge, setBanner }, attOpts),
      },
      opts
    );
  }

  function renderWorkItemAction(intent, hostBox, resultSchema = null) {
    const cls =
      intent.style === "primary"
        ? "oo-btn oo-btn-primary"
        : intent.style === "danger"
          ? "oo-btn oo-btn-danger"
          : "oo-btn";
    const btn = el("button", cls, intent.label || "执行");
    btn.type = "button";
    if (intent.id) btn.setAttribute("data-oo-interaction-id", String(intent.id));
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
        if (intent.fallback_prompt) await notifyChat(intent.fallback_prompt);
        return;
      }

      const execTool = intent.execution.tool;
      const execParams = { ...(intent.execution.params || {}) };
      if (execTool === "query_objects" && !execParams.session_id && state.activeSessionId) {
        execParams.session_id = state.activeSessionId;
      }
      const isCompleteOp =
        execTool === "work_items" && (execParams.op === "complete" || execParams.op === "sandbox_simulate_complete");
      const isRejectOp =
        execTool === "work_items" && (execParams.op === "reject" || execParams.op === "sandbox_simulate_reject");

      if (isCompleteOp || isRejectOp) {
        let promptBox = hostBox.querySelector(".oo-inline-confirm");
        if (promptBox) {
          promptBox.remove();
          return;
        }
        promptBox = el("form", "oo-form oo-inline-confirm");
        const rProps =
          isCompleteOp && resultSchema && resultSchema.properties && typeof resultSchema.properties === "object"
            ? Object.entries(resultSchema.properties)
            : [];
        const rReq = new Set(Array.isArray(resultSchema?.required) ? resultSchema.required : []);
        promptBox.appendChild(
          el(
            "div",
            "oo-form-head",
            isRejectOp ? "填写退单原因" : rProps.length > 0 ? "填写处理回执表单" : "填写完成说明（可选）"
          )
        );
        const structCtrls = new Map();
        if (rProps.length > 0) {
          const rGrid = el("div", "oo-form-grid");
          for (const [rk, rs] of rProps) {
            const box = el("div", "oo-field");
            const lbl = String(rs?.description || rs?.title || formatFieldLabel(rk));
            box.appendChild(el("label", "oo-label", lbl + (rReq.has(rk) ? " *" : "")));
            const isAttachmentField = Boolean(
              rs &&
                (rs["x-oo-attachment"] ||
                  rs.format === "oo-attachment" ||
                  (Array.isArray(rs.anyOf) &&
                    rs.anyOf.some((s) => s && (s["x-oo-attachment"] || s.format === "oo-attachment"))))
            );
            if (isAttachmentField) {
              box.className = "oo-field oo-field-wide";
              const attCtrl = createAttachmentInputWithCtx(
                { documentRef, root, state, el, bridge, setBanner },
                {
                  fname: rk,
                  fieldTitle: lbl,
                  initialValue: isAttachmentRefObj(rs?.default) ? rs.default : null,
                  disabled: false,
                  sessionId: execParams.session_id || state.activeSessionId,
                }
              );
              attCtrl.node.setAttribute("data-oo-result-field", rk);
              box.appendChild(attCtrl.node);
              rGrid.appendChild(box);
              structCtrls.set(rk, {
                ctrl: attCtrl.node,
                getAttachment: attCtrl.getValue,
                rtype: "attachment",
                required: rReq.has(rk),
                label: lbl,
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
                label: lbl,
              });
              continue;
            } else if (rtype === "enum") {
              c = el("select", "oo-input");
              const chLbls = (rs && rs["x-oo-choice-labels"]) || null;
              for (const ov of rs.enum || []) {
                const o = el("option", "", formatStatus(ov, chLbls));
                o.value = String(ov);
                if (rs?.default !== undefined && String(rs.default) === String(ov)) o.selected = true;
                c.appendChild(o);
              }
            } else if (rtype === "decimal") {
              c = el("input", "oo-input");
              c.type = "text";
              c.setAttribute("inputmode", "decimal");
              if (rs?.default !== undefined && rs?.default !== null) c.value = String(rs.default);
            } else if (rtype === "integer" || rtype === "number") {
              c = el("input", "oo-input");
              c.type = "number";
              c.step = rtype === "integer" ? "1" : "any";
              if (rs?.default !== undefined && rs?.default !== null) c.value = String(rs.default);
            } else if (LONG_TEXT_FIELD_RE.test(rk)) {
              box.className = "oo-field oo-field-wide";
              c = el("textarea", "oo-input oo-textarea");
              c.rows = 2;
              c.placeholder = `请输入${lbl}`;
              if (rs?.default !== undefined && rs?.default !== null) c.value = String(rs.default);
            } else {
              c = el("input", "oo-input");
              c.type = "text";
              c.placeholder = `请输入${lbl}`;
              if (rs?.default !== undefined && rs?.default !== null) c.value = String(rs.default);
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
        noteField.appendChild(
          el("label", "oo-label", isRejectOp ? "退单原因 *" : rProps.length > 0 ? "补充备注（可选）" : "处理说明")
        );
        const inp = el("input", "oo-input");
        inp.type = "text";
        inp.style.width = "100%";
        inp.placeholder = isRejectOp
          ? "请输入退单原因（必填）"
          : rProps.length > 0
            ? "如有其他补充情况可在此填写（可选）"
            : "请输入处理结论或完成说明";
        inp.setAttribute("data-oo-reason", "true");
        noteField.appendChild(inp);
        promptBox.appendChild(noteField);

        const errLine = el("div", "oo-form-err", "");
        errLine.style.display = "none";
        promptBox.appendChild(errLine);

        const bar = el("div", "oo-actions");
        const okBtn = el(
          "button",
          isRejectOp ? "oo-btn oo-btn-danger" : "oo-btn oo-btn-primary",
          isRejectOp ? "确认退回" : "确认完成"
        );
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
                if (attVal) rp[rk] = attVal;
              } else if (rm.rtype === "boolean") {
                const bVal = typeof rm.getBool === "function" ? rm.getBool() : Boolean(rm.ctrl.checked);
                if (bVal === null && rm.required) {
                  errLine.textContent = `请选择必填项：${rm.label}`;
                  errLine.style.display = "";
                  return;
                }
                if (bVal !== null) rp[rk] = bVal;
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
              if (firstStr) finalParams.resolution = String(firstStr);
            }
          }
          if (isRejectOp) finalParams.reason = note;
          else if (note) finalParams.resolution = note;
          const toastMsg = isRejectOp
            ? "✓ 已退回该任务"
            : "✓ 已提交处理回执，已归档至「我的已办」";
          await invokeServerTool(execTool, finalParams, `正在执行「${intent.label}」...`, {
            successToast: toastMsg,
          });
        });

        hostBox.appendChild(promptBox);
        if (typeof promptBox.scrollIntoView === "function") {
          promptBox.scrollIntoView({ behavior: "smooth", block: "end" });
        }
        if (typeof inp.focus === "function") inp.focus();
        return;
      }

      let wiToast = "";
      if (execTool === "work_items") {
        if (execParams.op === "start") wiToast = "✓ 已认领并开始处理";
        else if (execParams.op === "release") wiToast = "✓ 已释放回公共待抢池";
        else if (execParams.op === "cancel") wiToast = "✓ 已取消该任务";
      }
      await invokeServerTool(
        execTool,
        execParams,
        `正在执行「${intent.label || "操作"}」...`,
        wiToast ? { successToast: wiToast } : {}
      );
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
    const isPublicPortal = Boolean((card.actor && card.actor.role === "__public__") || role.public);

    // 0. 岗位操作指引置顶简报（首屏醒目可见摘要，点击可展开完整细则；公开自助服务页向外部访客隐藏内部员工指引）
    const sops = Array.isArray(role.sops) ? role.sops : [];
    if (!isPublicPortal && sops.length > 0) {
      const sopWrap = el("div", "oo-sop-banner");
      const sopHead = el("div", "oo-sop-head");
      const firstSop = sops[0] || {};
      const firstTitle = firstSop.trigger || firstSop.name || "操作指引";
      const firstSnippet = String(firstSop.instructions || "").replace(/\s+/g, " ").trim();
      const shortSnippet = firstSnippet.length > 48 ? `${firstSnippet.slice(0, 48)}…` : firstSnippet;
      const previewEl = el("div", "oo-sop-preview");
      previewEl.appendChild(el("strong", "", `📖 岗位操作指引（${sops.length}）：${firstTitle}`));
      if (shortSnippet) previewEl.appendChild(el("span", "", ` — ${shortSnippet}`));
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
        if (s.instructions) box.appendChild(el("div", "", s.instructions));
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

    // 0b. 公开门户对外对话柜台入口 (RFC-0012)
    if (isPublicPortal) {
      const portalChatSec = renderPublicRoleCounterSection(el, role, sid, counterChatCbs);
      if (portalChatSec) body.appendChild(portalChatSec);
    }

    // 1. 常用快捷办理（置顶首屏，统一表单交互）
    const wOps = Array.isArray(shortcuts.write_ops) ? shortcuts.write_ops : [];
    const rOps = Array.isArray(shortcuts.readonly_ops) ? shortcuts.readonly_ops : [];
    if (wOps.length > 0 || rOps.length > 0) {
      body.appendChild(el("div", "oo-sec-title", isPublicPortal ? "自助办理入口" : "快捷办理"));
      const bar = el("div", "oo-actions");
      const formHost = el("div", "oo-inline-form-host");
      const rlsLocks =
        card.actor && card.actor.rls_tags && typeof card.actor.rls_tags === "object" ? card.actor.rls_tags : {};

      const openShortcutForm = (targetName, displayLabel, readonly, schema, desc, requiresConfirm = false) => {
        const propEntries = schema && schema.properties ? Object.entries(schema.properties) : [];
        if (propEntries.length === 0) {
          if (readonly) {
            const { service, operation } = splitServiceTarget(targetName);
            invokeServerTool(
              "call_readonly_service",
              { session_id: sid, service, operation, params: {}, form_only: false },
              `正在查询「${displayLabel}」...`
            );
          } else {
            executeWriteAction({
              sessionId: sid,
              action: targetName,
              params: {},
              niceLabel: displayLabel,
              directCommit: !requiresConfirm,
            });
          }
          return;
        }
        // Unified interaction: always open a dedicated top-of-screen form card with fresh options
        if (bridge && typeof bridge.callServerTool === "function") {
          if (readonly) {
            const { service, operation } = splitServiceTarget(targetName);
            invokeServerTool(
              "call_readonly_service",
              { session_id: sid, service, operation, params: {}, form_only: true },
              `正在打开「${displayLabel}」查询表单...`
            );
          } else {
            invokeServerTool(
              "dry_run_action",
              { session_id: sid, action: targetName, params: {}, form_only: true },
              `正在打开「${displayLabel}」表单...`
            );
          }
          return;
        }
        clearNode(formHost);
        formHost.appendChild(
          buildSchemaForm({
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
            onClose: () => clearNode(formHost),
          })
        );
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
        const btn = el("button", "oo-btn", `🔍 ${label}`);
        btn.type = "button";
        btn.title = op.description || formatActionLabel(targetName);
        btn.addEventListener("click", () => openShortcutForm(targetName, label, true, op.input_schema, op.description, false));
        bar.appendChild(btn);
      }
      body.appendChild(bar);
      body.appendChild(formHost);
    }

    // 2. 待处理业务单据提醒 + 业务对象快查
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
          const looksPending =
            typeof ps.is_pending === "boolean"
              ? ps.is_pending
              : /^(open|pending|draft|in_progress|submitted|waiting|review|pending_approval|pending_review|dispatched|assigned|new|unpaid|requested|created|queued|preparing)$/.test(stLow) ||
                /^(待|未|草稿|审核|审批|处理中|已派|已提|已受|异常|挂起)/.test(stDisp);
          const pBtn = el(
            "button",
            looksPending ? "oo-pending-pill" : "oo-pending-pill oo-pending-pill-neutral",
            `${looksPending ? "🔔" : "📋"} ${stDisp}${eDisp}：${ps.count} 条`
          );
          pBtn.type = "button";
          pBtn.addEventListener("click", () =>
            invokeServerTool(
              "query_objects",
              {
                session_id: sid,
                entity: ps.entity,
                where: { [ps.status_field || "status"]: ps.status },
                limit: 20,
                view_mode: "table",
              },
              `正在查看${stDisp}${eDisp}...`
            )
          );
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
          eBtn.addEventListener("click", () =>
            invokeServerTool(
              "query_objects",
              { session_id: sid, entity: ename, limit: 20, view_mode: "table" },
              `正在查询 ${dispName}...`
            )
          );
          return eBtn;
        };

        if (navPlan.grouped && navPlan.groups.length > 0) {
          for (const grp of navPlan.groups) {
            const gWrap = el("div", "oo-collapse-wrap");
            gWrap.setAttribute("data-oo-entity-group", grp.key);
            let isOpen = !grp.defaultCollapsed;
            const gToggle = el(
              "button",
              "oo-btn oo-btn-subtle",
              `${grp.label}（${grp.items.length}） ${isOpen ? "▾" : "▸"}`
            );
            gToggle.type = "button";
            const gBody = el("div", "oo-actions oo-collapse-body");
            gBody.style.display = isOpen ? "" : "none";
            for (const ename of grp.items) gBody.appendChild(makeEntBtn(ename));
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
          const shouldCollapseZero =
            sortedEntities.length > 6 && sortedEntities.some((e) => (entityCounts[e] ?? 0) > 0);
          const mainEntities = shouldCollapseZero
            ? sortedEntities.filter((e) => (entityCounts[e] ?? 0) > 0)
            : sortedEntities;
          const zeroEntities = shouldCollapseZero
            ? sortedEntities.filter((e) => (entityCounts[e] ?? 0) === 0)
            : [];

          const eBar = el("div", "oo-actions");
          for (const ename of mainEntities) eBar.appendChild(makeEntBtn(ename));
          body.appendChild(eBar);

          if (zeroEntities.length > 0) {
            const zWrap = el("div", "oo-collapse-wrap");
            const zToggle = el("button", "oo-btn oo-btn-subtle", `📁 其他暂无记录的台账（${zeroEntities.length}） ▸`);
            zToggle.type = "button";
            const zBody = el("div", "oo-actions oo-collapse-body");
            zBody.style.display = "none";
            for (const ename of zeroEntities) zBody.appendChild(makeEntBtn(ename));
            let zOpen = false;
            zToggle.addEventListener("click", () => {
              zOpen = !zOpen;
              zBody.style.display = zOpen ? "" : "none";
              zToggle.textContent = `📁 其他暂无记录的台账（${zeroEntities.length}） ${zOpen ? "▾" : "▸"}`;
            });
            zWrap.append(zToggle, zBody);
            body.appendChild(zWrap);
          }
        }
      }
    }

    // 3. 收到协作回执 & 待办收件箱（对外公开服务台不显示内部待办箱）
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

    // Dual tabs: Active inbox vs My completed/rejected history
    const tabBar = el("div", "oo-tabs");
    const tabActive = el(
      "button",
      "oo-tab oo-tab-active",
      `待办任务（${myAndPoolItems.length}）`
    );
    tabActive.type = "button";
    const tabHist = el("button", "oo-tab", `我的已办（${histItems.length}）`);
    tabHist.type = "button";
    tabBar.append(tabActive, tabHist);
    body.appendChild(tabBar);

    const activePane = el("div", "oo-mailbox-pane");
    const histPane = el("div", "oo-mailbox-pane");
    histPane.style.display = "none";

    const renderPayloadKv = (container, payloadObj, extraLabels = null) => {
      if (!payloadObj || typeof payloadObj !== "object") return;
      const entries = Object.entries(payloadObj).filter(([, v]) => v !== "" && v !== null && v !== undefined);
      if (entries.length === 0) return;
      const kv = el("div", "oo-kv oo-kv-badges");
      const mbSid = card.session_id || state.activeSessionId;
      for (const [k, v] of entries) {
        const lbl = formatFieldLabel(k, (extraLabels && extraLabels[k]) || "", fieldLabels);
        if (isAttachmentRefObj(v)) {
          const wrap = el("span", "oo-badge");
          wrap.appendChild(el("span", "", `${lbl}：`));
          wrap.appendChild(
            renderAttachmentChipWithCtx({ documentRef, root, state, el, bridge, setBanner }, v, mbSid)
          );
          kv.appendChild(wrap);
          continue;
        }
        const valStr =
          ENUM_VALUE_FIELDS.has(k) && typeof v === "string"
            ? formatStatus(v)
            : typeof v === "object"
              ? JSON.stringify(v)
              : formatValue(v, k);
        const pillCls = semanticPillClass(k, v);
        kv.appendChild(el("span", pillCls || "oo-badge", `${lbl}：${valStr}`));
      }
      container.appendChild(kv);
    };

    const renderMailboxCardItem = (wi) => {
      const box = el("div", "oo-item");
      const top = el("div", "oo-item-top");
      top.appendChild(el("span", "oo-badge oo-badge-mailbox", wi.item_id || "任务"));
      if (wi.urgent) top.appendChild(el("span", "oo-pill oo-pill-danger", "🔥 紧急"));
      const stCls = wi.status === "IN_PROGRESS" ? "oo-pill oo-pill-info" : "oo-pill oo-pill-warn";
      top.appendChild(el("span", stCls, formatStatus(wi.status || "OPEN")));
      const fromDisp = wi.from_role_label || formatRoleLabel(wi.from_role, roleLabels);
      if (fromDisp) top.appendChild(el("span", "", `派单方：${fromDisp}`));
      if (wi.assignee_actor_id) top.appendChild(el("span", "oo-badge", `指定：${wi.assignee_label || wi.assignee_actor_id}`));
      if (wi.claimed_by) top.appendChild(el("span", "oo-badge oo-badge-warn", `认领人：${wi.claimed_by_label || wi.claimed_by}`));
      box.appendChild(top);
      if (wi.summary) box.appendChild(el("div", "", wi.summary));
      renderPayloadKv(box, wi.payload, wi.payload_field_labels || wi.result_field_labels);
      if (Array.isArray(wi.actions) && wi.actions.length > 0) {
        const bar = el("div", "oo-actions");
        const qBtn = buildQuickApproveButton(el, wi, card.session_id || state.activeSessionId, invokeServerTool);
        if (qBtn) bar.appendChild(qBtn);
        for (const act of wi.actions) bar.appendChild(renderWorkItemAction(act, box, wi.result_schema || null));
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
      const othToggle = el("button", "oo-btn", `👥 同事已指派/处理中的任务（${otherItems.length}） ▸`);
      othToggle.type = "button";
      const othBody = el("div", "oo-collapse-body");
      othBody.style.display = "none";
      for (const wi of otherItems) othBody.appendChild(renderMailboxCardItem(wi));
      let othOpen = false;
      othToggle.addEventListener("click", () => {
        othOpen = !othOpen;
        othBody.style.display = othOpen ? "" : "none";
        othToggle.textContent = `👥 同事已指派/处理中的任务（${otherItems.length}） ${othOpen ? "▾" : "▸"}`;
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
        if (fromDisp) top.appendChild(el("span", "", `派单方：${fromDisp}`));
        box.appendChild(top);
        if (h.summary) box.appendChild(el("div", "", h.summary));
        const hRpVals = h.result_payload && typeof h.result_payload === "object"
          ? Object.values(h.result_payload).map((v) => String(v ?? "").trim())
          : [];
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
          if (st === p.fsm.current) cls += " oo-fsm-cur";
          else if (nextSet.has(st) && !isNegTerm) cls += " oo-fsm-next";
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
        if (latest.item_id) rHead.appendChild(el("span", "oo-badge", latest.item_id));
        box.appendChild(rHead);
        const rKv = el("div", "oo-kv oo-kv-badges");
        if (Array.isArray(latest.fields) && latest.fields.length > 0) {
          for (const rf of latest.fields) {
            if (isAttachmentRefObj(rf.value)) {
              const wrap = el("span", "oo-badge");
              wrap.appendChild(el("span", "", `${formatFieldLabel(rf.key, rf.label)}：`));
              wrap.appendChild(
                renderAttachmentChipWithCtx({ documentRef, root, state, el, bridge, setBanner }, rf.value, sid)
              );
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
          box.appendChild(
            el("div", "oo-receipt-hint", "提示：点击下方相关操作按钮时，系统已自动带入以上回执内容，核对后直接提交即可。")
          );
        }
        body.appendChild(box);
      }

      body.appendChild(el("div", "oo-sec-title", "详细信息"));
      const grid = el("div", "oo-grid");
      const entLabels = p.entity_labels && typeof p.entity_labels === "object" ? p.entity_labels : {};
      const detailRoleLabels = p.role_labels && typeof p.role_labels === "object" ? p.role_labels : {};
      const detailActorLabels = p.actor_labels && typeof p.actor_labels === "object" ? p.actor_labels : {};
      const mapActorOrRole = (fname, rawV) => {
        if (typeof rawV !== "string" || !rawV) return null;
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
        if (isHiddenNoiseField(f.name, f.value)) continue;
        if (f.name === "price" && amtTotalNum !== null) {
          const pNum = _extractNumericAmount(f.value);
          if (pNum !== null && Math.abs(pNum - amtTotalNum) < 1e-6) continue;
        }
        const kv = el("div", "oo-kv");
        const kRow = el("div", "oo-kv-k");
        const fLabel = formatFieldLabel(f.name, f.label);
        const kSpan = el("span", "", fLabel);
        if (f.masked) kSpan.title = `${fLabel}（已脱敏保护）`;
        else if (fLabel !== f.name) kSpan.title = fLabel;
        kRow.appendChild(kSpan);
        if (f.masked) kRow.appendChild(el("span", "oo-badge oo-badge-mask", "🔒 已脱敏"));
        if (f.rls) kRow.appendChild(el("span", "oo-badge", "数据范围"));
        if (f.ref_target) {
          const refDisp = f.ref_target_label || formatEntityLabel(f.ref_target, entLabels);
          const followIntent = !f.masked && f.value !== null && f.value !== undefined && String(f.value) !== ""
            ? (Array.isArray(card.interactions) ? card.interactions : []).find((it) => it && it.id === `follow_${f.name}_${f.value}`)
            : null;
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
        const entStatusVal =
          (p.fsm && p.fsm.current) ||
          ((Array.isArray(p.fields) && p.fields.find((x) => x && x.name === "status")?.value) || "");
        const sbSync = formatSandboxSyncDisplay(card.mode, f.name, f.value, entStatusVal);
        const mappedAR = !f.masked ? mapActorOrRole(f.name, f.value) : null;
        const valDisplay = sbSync
          ? sbSync.text
          : f.display_value
            ? String(f.display_value)
            : mappedAR
              ? mappedAR
              : f.choice_labels && f.value !== null && f.value !== undefined && f.choice_labels[String(f.value)]
                ? String(f.choice_labels[String(f.value)])
                : ENUM_VALUE_FIELDS.has(f.name) && typeof f.value === "string"
                  ? formatStatus(f.value, p.state_labels)
                  : formatValue(f.value, f.name, fLabel);
        const vDiv = el("div", "oo-kv-v");
        const pillCls = sbSync ? sbSync.pillCls : semanticPillClass(f.name, f.value);
        if (!f.masked && isAttachmentRefObj(f.value)) {
          vDiv.appendChild(renderAttachmentChipWithCtx({ documentRef, root, state, el, bridge, setBanner }, f.value, sid));
        } else if (pillCls) vDiv.appendChild(el("span", pillCls, valDisplay));
        else vDiv.textContent = valDisplay;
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
          const cls = isDanger
            ? "oo-btn oo-btn-danger"
            : a.style === "secondary"
              ? "oo-btn"
              : "oo-btn oo-btn-primary";
          const label = formatActionLabel(a.action, a.description);
          const btn = el("button", cls, isDanger ? `⚠ ${label}` : `⚡ ${label}`);
          btn.type = "button";
          btn.title = a.description || formatActionLabel(a.action);
          btn.addEventListener("click", () => {
            const schemaProps =
              a.input_schema && a.input_schema.properties ? Object.keys(a.input_schema.properties) : [];
            const prefill =
              a.prefill && typeof a.prefill === "object" ? a.prefill : { [p.primary_key_field]: p.primary_key };
            const suggested = a.suggested_params && typeof a.suggested_params === "object" ? a.suggested_params : {};
            const rlsLocks =
              card.actor && card.actor.rls_tags && typeof card.actor.rls_tags === "object"
                ? card.actor.rls_tags
                : {};
            const lockedKeys = new Set([...Object.keys(rlsLocks), ...Object.keys(prefill)]);
            const editableProps = schemaProps.filter((k) => !lockedKeys.has(k));
            if (editableProps.length > 0) {
              clearNode(entFormHost);
              const fEl = buildSchemaForm({
                sessionId: sid, targetName: a.action, displayLabel: label, readonly: false,
                inputSchema: a.input_schema, initialParams: { ...suggested, ...prefill },
                lockedFields: { ...rlsLocks, ...prefill }, description: a.description,
                requiresConfirm: needsConfirm, actionStyle: a.style || null, mode: card.mode || "live", onClose: () => clearNode(entFormHost),
              });
              entFormHost.appendChild(fEl);
              if (typeof fEl.scrollIntoView === "function") fEl.scrollIntoView({ behavior: "smooth", block: "nearest" });
            } else {
              executeWriteAction({ sessionId: sid, action: a.action, params: prefill, niceLabel: label, directCommit: !needsConfirm });
            }
          });
          bar.appendChild(btn);
        }
        body.appendChild(bar);
        body.appendChild(entFormHost);
      }

      // 主从关联子表（360° 业务穿透，返回时记忆上次所在页签）
      const relTables = Array.isArray(p.related_tables) ? p.related_tables : [];
      if (relTables.length > 0) {
        body.appendChild(el("div", "oo-sec-title", "关联业务单据"));
        const tabBar = el("div", "oo-tabs");
        const tabPanel = el("div", "oo-tab-panel");
        const relMemKey = `${p.entity_type || ""}:${p.primary_key ?? ""}`;
        let activeIdx = Number(state.activeRelTabByKey.get(relMemKey) || 0);
        if (activeIdx < 0 || activeIdx >= relTables.length) activeIdx = 0;

        const renderChildPanel = (idx) => {
          activeIdx = idx;
          state.activeRelTabByKey.set(relMemKey, idx);
          clearNode(tabPanel);
          const t = relTables[idx];
          if (!t) return;
          const tRows = Array.isArray(t.rows) ? t.rows : [];
          const tCols = filterRedundantAliasColumns(
            (Array.isArray(t.columns) ? t.columns : []).filter((c) => !isHiddenNoiseField(c.name, null)),
            tRows
          );
          const tRefLabels = t.ref_labels && typeof t.ref_labels === "object" ? t.ref_labels : {};
          const tDispName = formatEntityLabel(t.entity_type, { [t.entity_type]: t.label });
          if (tRows.length === 0) {
            tabPanel.appendChild(el("div", "oo-kv", `暂无关联的 ${tDispName} 记录`));
            return;
          }
          const tbl = el("table", "oo-table oo-table-related");
          const thead = documentRef.createElement("thead");
          const trH = documentRef.createElement("tr");
          for (const c of tCols) {
            const colLabel = formatFieldLabel(c.name, c.label);
            const th = el("th", "", c.masked ? `🔒 ${colLabel}` : colLabel);
            th.title = c.masked ? `${colLabel}（已脱敏保护）` : colLabel !== c.name ? colLabel : "";
            trH.appendChild(th);
          }
          thead.appendChild(trH);
          tbl.appendChild(thead);

          const tbody = documentRef.createElement("tbody");
          const cEntity = t.entity_type;
          const cPk = t.primary_key_field || (tCols[0] ? tCols[0].name : null);
          for (const r of tRows) {
            const tr = documentRef.createElement("tr");
            if (cEntity && cPk && r[cPk] !== undefined && r[cPk] !== null) {
              tr.className = "oo-row-clickable";
              tr.title = `点击查看 ${tDispName} · ${r[cPk]} 详情`;
              tr.addEventListener("click", () => {
                invokeServerTool(
                  "query_objects",
                  { session_id: sid, entity: cEntity, where: { [cPk]: r[cPk] }, limit: 1 },
                  `正在打开 ${tDispName} · ${r[cPk]} 详情...`
                );
              });
            }
            for (const c of tCols) {
              const rawV = r[c.name];
              const mappedRef =
                !c.masked && tRefLabels[c.name] && rawV !== null && rawV !== undefined
                  ? tRefLabels[c.name][String(rawV)]
                  : null;
              const mappedChildAR = !c.masked ? mapActorOrRole(c.name, rawV) : null;
              const tStateLabels = t.state_labels && typeof t.state_labels === "object" ? t.state_labels : p.state_labels;
              const txt = mappedRef
                ? mappedRef
                : mappedChildAR
                  ? mappedChildAR
                  : c.choice_labels && rawV !== null && rawV !== undefined && c.choice_labels[String(rawV)]
                    ? String(c.choice_labels[String(rawV)])
                    : ENUM_VALUE_FIELDS.has(c.name) && typeof rawV === "string"
                      ? formatStatus(rawV, tStateLabels)
                      : formatValue(rawV, c.name, c.label || "");
              const td = el("td", txt.length > 12 ? "oo-cell-wrap" : "");
              const pillCls = !mappedRef ? semanticPillClass(c.name, rawV) : "";
              if (pillCls) td.appendChild(el("span", pillCls, txt));
              else td.textContent = txt;
              if (txt.length > 12) td.title = txt;
              tr.appendChild(td);
            }
            tbody.appendChild(tr);
          }
          tbl.appendChild(tbody);
          const wrapTbl = el("div", "oo-table-wrap");
          wrapTbl.appendChild(tbl);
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
              if (j === idx) b.classList.add("oo-tab-active");
              else b.classList.remove("oo-tab-active");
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

    // 列表视图（搜索 + 条件筛选 + 表头排序 + 分页 + 点击行下钻到详情卡）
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
        view_mode: "table",
      };
      if (nextSearch) args.search = nextSearch;
      invokeServerTool("query_objects", args, `正在查询 ${entityDisplayLabel}...`);
    };

    if (entityName) {
      const toolbar = el("form", "oo-toolbar");
      const searchInp = el("input", "oo-input oo-search-input");
      searchInp.type = "text";
      searchInp.value = curSearch;
      searchInp.placeholder = `搜索 ${entityDisplayLabel}（编号、名称、关联对象…）`;
      searchInp.setAttribute("data-oo-table-search", "true");
      const searchBtn = el("button", "oo-btn oo-btn-primary", "🔍 搜索");
      searchBtn.type = "submit";
      toolbar.append(searchInp, searchBtn);
      if (curSearch || Object.keys(appliedFilters).length > 0 || curOrderBy.length > 0) {
        const resetBtn = el("button", "oo-btn", "重置");
        resetBtn.type = "button";
        resetBtn.addEventListener("click", () =>
          requeryTable({ where: {}, search: "", order_by: [], offset: 0 })
        );
        toolbar.appendChild(resetBtn);
      }
      toolbar.addEventListener("submit", (ev) => {
        if (ev && typeof ev.preventDefault === "function") ev.preventDefault();
        requeryTable({ search: String(searchInp.value || "").trim(), offset: 0 });
      });
      body.appendChild(toolbar);

      const facets = Array.isArray(p.filter_facets) ? p.filter_facets : [];
      const actorRls = card.actor && card.actor.rls_tags && typeof card.actor.rls_tags === "object" ? card.actor.rls_tags : {};
      for (const facet of facets) {
        if (!facet || !facet.field || !Array.isArray(facet.values) || facet.values.length === 0) continue;
        // Hide single-value RLS locked facet rows (other tenants' values always return 0 rows)
        if (Object.prototype.hasOwnProperty.call(actorRls, facet.field)) continue;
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
          const lblMap = (colSpec && colSpec.choice_labels) || p.state_labels || null;
          const vBtn = el("button", active ? "oo-btn oo-btn-on" : "oo-btn", formatStatus(v, lblMap));
          vBtn.type = "button";
          vBtn.addEventListener("click", () => {
            const nw = { ...appliedFilters };
            if (active) delete nw[facet.field];
            else nw[facet.field] = v;
            requeryTable({ where: nw, offset: 0 });
          });
          fRow.appendChild(vBtn);
        }
        body.appendChild(fRow);
      }
    }

    const rows = Array.isArray(p.rows) ? p.rows : [];
    const pkFieldInit = p.primary_key_field || (Array.isArray(p.columns) && p.columns[0] ? p.columns[0].name : "");
    const cols = filterRedundantAliasColumns(
      (Array.isArray(p.columns) ? p.columns : []).filter((c) => !isHiddenNoiseField(c.name, null)),
      rows,
      pkFieldInit
    );
    const createBar = renderEntityTableCreateButtons(el, p.create_actions, sid, { invokeServerTool, executeWriteAction });
    if (createBar) body.appendChild(createBar);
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
      const thText = (c.masked ? `🔒 ${colLabel}` : colLabel) + sortArrow;
      const th = el("th", sortable ? "oo-th-sort" : "", thText);
      th.title = sortable
        ? `点击按「${colLabel}」排序`
        : c.masked
          ? `${colLabel}（已脱敏保护）`
          : colLabel;
      if (sortable) {
        th.addEventListener("click", () => {
          const nextSort = isAsc ? `-${c.name}` : c.name;
          requeryTable({ order_by: [nextSort], offset: 0 });
        });
      }
      trH.appendChild(th);
    }
    if (hasRowActions) trH.appendChild(el("th", "oo-wb-act-col", "操作"));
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
          invokeServerTool(
            "query_objects",
            { session_id: sid, entity: entityName, where: { [pkField]: r[pkField] }, limit: 1 },
            `正在打开 ${r[pkField]} 详情...`
          );
        });
      }
      const tblRoleLabels = p.role_labels && typeof p.role_labels === "object" ? p.role_labels : {};
      const tblActorLabels = p.actor_labels && typeof p.actor_labels === "object" ? p.actor_labels : {};
      for (const c of cols) {
        const rawV = r[c.name];
        const mappedRef =
          !c.masked && refLabels[c.name] && rawV !== null && rawV !== undefined
            ? refLabels[c.name][String(rawV)]
            : null;
        const mappedTblAR =
          !c.masked && typeof rawV === "string" && rawV
            ? (c.name === "from_role" || c.name === "reply_role" || c.name === "to_target"
                ? formatRoleLabel(rawV, tblRoleLabels)
                : Object.prototype.hasOwnProperty.call(tblActorLabels, rawV)
                  ? String(tblActorLabels[rawV])
                  : /^(?:human|organ|agent_ext|mailbox|m0):/.test(rawV)
                    ? formatRoleLabel(rawV.split(":")[1] || rawV, tblRoleLabels)
                    : null)
            : null;
        const txt = mappedRef
          ? mappedRef
          : mappedTblAR
            ? mappedTblAR
            : c.choice_labels && rawV !== null && rawV !== undefined && c.choice_labels[String(rawV)]
              ? String(c.choice_labels[String(rawV)])
              : ENUM_VALUE_FIELDS.has(c.name) && typeof rawV === "string"
                ? formatStatus(rawV, p.state_labels)
                : formatValue(rawV, c.name, c.label || "");
        const td = el("td", txt.length > 16 ? "oo-cell-wrap" : "");
        const pillCls = !mappedRef ? semanticPillClass(c.name, rawV) : "";
        if (!c.masked && isAttachmentRefObj(rawV)) {
          td.appendChild(renderAttachmentChipWithCtx({ documentRef, root, state, el, bridge, setBanner }, rawV, sid));
        } else if (pillCls) td.appendChild(el("span", pillCls, txt));
        else td.textContent = txt;
        if (txt.length > 16) td.title = txt;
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
    return renderServicePayloadWithCtx(
      { documentRef, state, el, clearNode, buildSchemaForm },
      body,
      card
    );
  }

  function renderCard(card) {
    const wrap = el("div", "oo-card-wrap" + (card.mode === "sandbox" ? " oo-sandbox" : ""));
    wrap.setAttribute("data-oo-card-type", card.card_type);
    wrap.setAttribute("data-oo-card-mode", card.mode || "live");

    const navigateToHistoryIdx = (idx) => {
      const target = state.history[idx];
      if (!target) return;
      const isStale = (target._ooWriteGen ?? 0) < (state.writeGeneration || 0);
      const mustRefreshHome = target.card_type === "role" || target.card_type === "mailbox";
      state.history = state.history.slice(0, idx);
      state.banner = null;
      if ((isStale || mustRefreshHome) && target.session_id) {
        if (target.card_type === "entity" && target.payload?.view === "detail" && target.payload?.entity_type && target.payload?.primary_key_field && target.payload?.primary_key !== undefined) {
          return invokeServerTool(
            "query_objects",
            {
              session_id: target.session_id,
              entity: target.payload.entity_type,
              where: { [target.payload.primary_key_field]: target.payload.primary_key },
            },
            "正在刷新最新单据状态...",
            { replaceTop: true }
          );
        }
        if (target.card_type === "entity" && target.payload?.view === "table" && target.payload?.entity_type) {
          return invokeServerTool(
            "query_objects",
            { session_id: target.session_id, entity: target.payload.entity_type, limit: 20, view_mode: "table" },
            "正在刷新最新列表...",
            { replaceTop: true }
          );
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
    const isSituationHome = Boolean(
      card.card_type === "role" && !isPublicCard && card.payload && card.payload.dashboard && typeof card.payload.dashboard === "object"
    );
    const suppressRedundantChrome = Boolean(
      isSituationHome && ((state.hideSessionBar && card.mode !== "sandbox") || (!state.hideSessionBar && state.sessions.length > 0))
    );
    const actor = card.actor || {};
    const cardPayload = card.payload || {};
    const cardRoleLabels = cardPayload.role_labels && typeof cardPayload.role_labels === "object" ? cardPayload.role_labels : {};
    if (!suppressRedundantChrome) {
      head.appendChild(
        el("span", `oo-badge oo-badge-${card.card_type}`, isPublicCard ? "自助服务" : CARD_TYPE_LABELS[card.card_type] || card.card_type)
      );
      head.appendChild(el("span", "oo-title", card.title || CARD_TYPE_LABELS[card.card_type] || "业务卡片"));
      if (!isPublicCard && actor.display_name) {
        head.appendChild(el("span", "oo-actor-chip", `${actor.actor_type === "agent" ? "🤖" : "👤"} ${actor.display_name}`));
      }
      if (!isPublicCard && !(state.hideSessionBar && card.mode !== "sandbox")) {
        head.appendChild(
          el(
            "span",
            card.mode === "sandbox" ? "oo-badge oo-badge-sandbox" : "oo-badge oo-badge-live",
            card.mode === "sandbox" ? "沙盘模式" : "正式库"
          )
        );
      }
    }

    const btnJson = el("button", "oo-btn oo-btn-subtle", "原始数据");
    btnJson.type = "button";
    btnJson.title = "查看/隐藏原始结构化数据";
    if (!isPublicCard && state.showDebugJson) head.appendChild(btnJson);
    if (!suppressRedundantChrome || head.children.length > 0) wrap.appendChild(head);

    // Clickable Breadcrumbs when navigated deeper than home (collapsed cleanly when > 4 ancestors)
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
      const hasPublicWrites = Boolean(
        cardPayload.shortcuts && Array.isArray(cardPayload.shortcuts.write_ops) && cardPayload.shortcuts.write_ops.length > 0
      );
      sub.appendChild(
        el("span", "", hasPublicWrites ? "面向外部客户与访客的对外公开服务窗口" : "面向社会公众与外部单位的只读公开信息查询")
      );
    }
    if (actor.actor_type === "agent" && !isPublicCard) {
      sub.appendChild(el("span", "oo-badge oo-badge-role", "🤖 数字员工"));
    }
    if (actor.rls_tags && Object.keys(actor.rls_tags).length > 0) {
      const rlsLabels =
        (actor.rls_labels && typeof actor.rls_labels === "object" ? actor.rls_labels : null) ||
        (cardPayload.field_labels && typeof cardPayload.field_labels === "object" ? cardPayload.field_labels : null);
      const rlsValLabels =
        actor.rls_value_labels && typeof actor.rls_value_labels === "object" ? actor.rls_value_labels : {};
      const rlsText = Object.entries(actor.rls_tags)
        .map(
          ([k, v]) =>
            `${formatFieldLabel(k, (rlsLabels && rlsLabels[k]) || "", rlsLabels)}：${rlsValLabels[k] || formatStatus(v)}`
        )
        .join("，");
      sub.appendChild(el("span", "oo-badge", `数据范围：${rlsText}`));
    }
    if (card.subtitle) {
      const dupMeta =
        (card.ontology &&
          card.subtitle.includes(card.ontology) &&
          (card.subtitle.includes("LIVE") || card.subtitle.includes("SANDBOX"))) ||
        (actor.display_name && (card.subtitle === `操作员：${actor.display_name}` || card.subtitle === `经办人：${actor.display_name}`)) ||
        (isPublicCard && card.subtitle.startsWith("操作员："));
      if (!dupMeta) sub.appendChild(el("span", "", formatSubtitle(card.subtitle, cardPayload.state_labels || null)));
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
          const resetBtn = el("button", "oo-btn oo-btn-warn-subtle", "🧹 重置沙盘");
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
              return invokeServerTool(
                "world_ops",
                { session_id: card.session_id, op: "reset_sandbox", ui_initiated: true },
                "正在同步正式库最新快照到沙盘...",
                { replaceTop: true, successToast: "✓ 已同步为当前正式库最新快照（沙盘独立演练，不影响正式数据）" }
              );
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
      const isDirectChildOfHome =
        !isMailbox &&
        !isRoleHome &&
        state.history.length === 1 &&
        state.history[0] &&
        (state.history[0].card_type === "role" || state.history[0].card_type === "mailbox");
      if (!isDirectChildOfHome) {
        const wbBtn = el(
          "button",
          "oo-btn",
          isMailbox ? "↻ 刷新收件箱" : isRoleHome ? "↻ 刷新工作台" : "🏠 返回工作台"
        );
        wbBtn.type = "button";
        wbBtn.addEventListener("click", () => {
          if (!isMailbox && !isRoleHome) state.history = [];
          return isMailbox
            ? invokeServerTool("work_items", { session_id: card.session_id, op: "inbox" }, "正在刷新任务收件箱...")
            : invokeServerTool("get_role_handbook", { session_id: card.session_id }, "正在加载岗位工作台...");
        });
        subActions.appendChild(wbBtn);
      }
      if (subActions.children.length > 0) sub.appendChild(subActions);
    }
    if (!suppressRedundantChrome || card.mode === "sandbox") wrap.appendChild(sub);

    const body = el("div", "oo-body");
    const servicePhase = card.card_type === "service" && card.payload ? card.payload.phase : "";
    const isTopConfirm =
      (servicePhase === "dry_run_preview" || servicePhase === "committed") &&
      Array.isArray(card.interactions) &&
      card.interactions.length > 0;
    if (isTopConfirm) {
      const cardOb = Array.isArray(card.payload?.staged_outbox) ? card.payload.staged_outbox : [];
      const cardHasSyncReject =
        servicePhase === "committed" &&
        cardOb.some((ob) => ob && ob.outbox_result && (ob.outbox_result.rejected || String(ob.outbox_result.outcome || "").startsWith("rejected")));
      const topBar = el(
        "div",
        servicePhase === "committed" && !cardHasSyncReject ? "oo-confirm-bar oo-confirm-ok" : "oo-confirm-bar"
      );
      const cardHasSandboxOb = card.mode === "sandbox" && cardOb.length > 0;
      topBar.appendChild(
        el(
          "span",
          "oo-confirm-hint",
          cardHasSyncReject
            ? "对端已明确拒收并完成本地自动冲正/关单，可进入关联单据核对最终账目："
            : servicePhase === "committed" && cardHasSandboxOb
            ? "🧪 沙盘演练已提交（外发指令已自动熔断，不会写入真实外部系统），可进入关联单据核对沙盘状态："
            : servicePhase === "committed"
            ? "操作已提交生效，可直接进入关联单据继续下一步："
            : cardHasSandboxOb
            ? "🧪 沙盘演练模式：确认后不会向真实外部系统写入，外部指令将被自动熔断："
            : "核对下方变动无误后请点击确认："
        )
      );
      const btnGroup = el("div", "oo-actions oo-actions-inline");
      for (const intent of card.interactions) {
        btnGroup.appendChild(renderWorkItemAction(intent, body));
      }
      topBar.appendChild(btnGroup);
      body.appendChild(topBar);
    }

    if (card.card_type === "role") {
      if (isSituationHome) {
        body.appendChild(
          renderSituationHome(el, card, state, {
            invokeServerTool,
            executeWriteAction,
            render,
            onToggleStaffQueue: () => counterChatCbs.toggleStaffQueue(),
            renderInboxSection: (hostEl, c) => renderRoleInboxSection(el, hostEl, c, { renderWorkItemAction, showEmpty: true }),
            renderRepliesSection: (hostEl, c) => renderRoleRepliesSection(el, hostEl, c, state, { renderWorkItemAction, render }),
          })
        );
      } else {
        renderRolePayload(body, card);
      }
    } else if (card.card_type === "mailbox") renderMailboxPayload(body, card);
    else if (card.card_type === "entity") renderEntityPayload(body, card);
    else if (card.card_type === "service") renderServicePayload(body, card);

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
      const syncBtn = el("button", "oo-btn", isErr ? "💬 将拦截原因同步到对话" : "💬 同步当前状态到对话");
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
        if (showingJson) btnJson.classList.add("oo-btn-on");
        else btnJson.classList.remove("oo-btn-on");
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
    render: () => render(),
  });
  societyCbs.onLocalRender = () => render();
  societyCbs.onOpenCounterChat = (opts) => counterChatCbs.openCounterChat(opts);

  function render() {
    clearNode(root);
    const shell = el("div", "oo-shell");

    const isPublicActive = Boolean(
      state.currentCard && state.currentCard.actor && state.currentCard.actor.role === "__public__"
    );
    const { activeSid: activeSidForDash, entry: activeDashEntry } = syncDashboardCache(state, isPublicActive);
    if (state.sessions.length > 0 && state.currentCard && !isPublicActive && !state.hideSessionBar) {
      const swCbs = createSwitcherCallbacks({ state, bridge, extractToolPayload, invokeServerTool, render });
      const bindCbs = createBindingsCallbacks({ state, bridge, extractToolPayload, invokeServerTool, render });
      shell.appendChild(
        renderIdentitySwitcher(el, clearNode, state, {
          formatActorRole,
          ...swCbs,
          onToggleBindings: () => {
            state._bindingsOpen = !state._bindingsOpen;
            if (state._bindingsOpen) { state._societyOpen = false; state._sopDrawerOpen = false; bindCbs.loadBindings(); }
            else bindCbs.closeBindings();
          },
          onToggleSociety: () => {
            const wasChat = counterChatCbs.ensureChat().open;
            counterChatCbs.ensureChat().open = false;
            state._societyOpen = wasChat ? true : !state._societyOpen;
            if (state._societyOpen) { state._bindingsOpen = false; state._sopDrawerOpen = false; counterChatCbs.ensureQueue().open = false; state.banner = null; societyCbs.loadSociety(); }
            else render();
          },
          onToggleStaffQueue: () => counterChatCbs.toggleStaffQueue(),
          onCloseCounterChat: () => { counterChatCbs.closeCounterChat(); if (state._societyOpen) societyCbs.loadSociety(); },
          onToggleSop: () => { state._sopDrawerOpen = !state._sopDrawerOpen; render(); },
          onRefreshActive: () => {
            if (!activeSidForDash) return;
            state._wbSubView = "home";
            invokeServerTool("get_role_handbook", { session_id: activeSidForDash }, "正在刷新工作台...", { replaceTop: true });
          },
        })
      );
      if (state._bindingsOpen) {
        shell.appendChild(
          renderBindingsPanel(el, state, {
            onRefresh: () => bindCbs.loadBindings(),
            onSuspend: (b) => bindCbs.mutateBinding("suspend_binding", b),
            onRevoke: (b) => bindCbs.mutateBinding("revoke_binding", b),
            onAccept: (b) => bindCbs.mutateBinding("accept_binding", b),
            onClose: bindCbs.closeBindings,
            onToggleBindAgentForm: bindCbs.toggleBindAgentForm,
            onBindExternalAgent: bindCbs.bindExternalAgent,
            onDismissIssuedLease: bindCbs.dismissIssuedLease,
            onSwitchToAdmin: bindCbs.switchToAdmin,
            onRender: render,
          })
        );
      }
    }
    if (counterChatCbs.ensureQueue().open && state.currentCard && !isPublicActive) {
      shell.appendChild(renderStaffReceptionDrawer(el, state, counterChatCbs));
    }
    if (state._sopDrawerOpen && state.currentCard) {
      const memCbs = createMemoryCallbacks({ state, bridge, extractToolPayload, render });
      shell.appendChild(
        renderMemorySopDrawer(el, state, memCbs, {
          onClose: () => { state._sopDrawerOpen = false; render(); },
          isPublic: isPublicActive,
        })
      );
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
      shell.appendChild(
        renderSocietyPanel(el, state, societyCbs, state.currentCard ? { onClose: () => { state._societyOpen = false; render(); } } : {})
      );
    } else if (state.currentCard) {
      shell.appendChild(
        mountSituationLayout(el, state, {
          activeSid: activeSidForDash,
          dashEntry: activeDashEntry,
          cardEl: renderCard(state.currentCard),
          invokeServerTool,
          render,
        })
      );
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
      empty.appendChild(
        el(
          "div",
          "",
          "当前还没有打开的业务会话。请在对话中直接说出您要进入的业务和岗位（例如“用对应业务岗位身份打开系统工作台”），启动后这里会自动展示可交互的岗位、对象与服务卡片。"
        )
      );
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
    if (parsed.sessions) state.sessions = parsed.sessions;
    if (parsed.data && parsed.data.switcher_mode) state.switcherMode = parsed.data.switcher_mode;
    if (parsed.data && parsed.data.roster !== undefined) state.identityRoster = parsed.data.roster;
    if (parsed.data && parsed.data.society !== undefined) state.societyOverview = parsed.data.society;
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
        if (matchedS) recordRecentIdentity(state, matchedS);
      }
      const applied = focusSync.handleRemoteCard(parsed.card, parsed.data && parsed.data.focus_seq, { fromAgent: true });
      if (parsed.data && Array.isArray(parsed.data.linked_identities)) {
        state.linkedIdentities = parsed.data.linked_identities;
      }
      if (!applied) {
        if (parsed.sessions && !state.isFormDirty) render();
        else refreshBannerBar();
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
    markFormDirty: (v) => { state.isFormDirty = Boolean(v); },
    setHostOptions: (opts) => {
      let changed = false;
      if (opts && typeof opts.hideSessionBar === "boolean") { state.hideSessionBar = opts.hideSessionBar; changed = true; }
      if (opts && typeof opts.showDebugTools === "boolean") { state.showDebugJson = opts.showDebugTools; changed = true; }
      if (changed) render();
    },
    setLoading(text) {
      state.loadingText = text || "";
      if (bannerHost && (state.isFormDirty || state.currentCard)) {
        refreshBannerBar();
      } else {
        render();
      }
    },
    applyToolResult: applyToolResultImpl,
  };
}
