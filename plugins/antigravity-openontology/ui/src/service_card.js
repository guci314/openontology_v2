/**
 * OpenOntology M0 Service Card Renderer (extracted from renderer.js).
 *
 * Renders form, rejected, dry_run_preview, committed, and readonly_result phases
 * including outbox staging, sync rejection banners, dispatched work items, and entity diffs.
 */

import { resolveOutboxStatusPill } from "./workbench_dashboard.js";
import {
  DIFF_OP_LABELS,
  ENUM_VALUE_FIELDS,
  PHASE_LABELS,
  formatActionLabel,
  formatEntityLabel,
  formatFieldLabel,
  formatRoleLabel,
  formatStatus,
  formatValue,
  orderedParamEntries,
  resolveCurrencySymbol,
} from "./formatters.js";

export function renderServicePayloadWithCtx(ctx, body, card) {
  const { documentRef, state, el, clearNode, buildSchemaForm } = ctx;
  const p = card.payload || {};
  const phase = p.phase || "readonly_result";
  const sid = card.session_id || state.activeSessionId;

  const strip = el("div", "oo-item-top");
  const phaseCls =
    phase === "rejected"
      ? "oo-badge oo-badge-err"
      : phase === "dry_run_preview"
        ? "oo-badge oo-badge-warn"
        : "oo-badge oo-badge-service";
  strip.appendChild(el("span", phaseCls, phase === "rejected" ? "校验未通过" : PHASE_LABELS[phase] || phase));
  if (p.invariants_passed === true) strip.appendChild(el("span", "oo-badge oo-badge-live", "✓ 业务规则校验通过"));
  if (p.run_id && state.showDebugJson) strip.appendChild(el("span", "oo-badge oo-badge-mask", `流水号：${p.run_id}`));
  body.appendChild(strip);

  if (p.error) {
    const errBox = el("div", "oo-item oo-item-err");
    errBox.appendChild(el("strong", "", "提示："));
    errBox.appendChild(el("span", "", p.error.message || p.error.code || "请检查参数后重试"));
    body.appendChild(errBox);
  }

  const targetInfo = p.target || {};
  const targetName = String(targetInfo.name || card.title || "业务服务");
  const displayLabel = formatActionLabel(targetName, targetInfo.description);
  const isReadonly = Boolean(targetInfo.readonly || phase === "readonly_result");
  const reqConfirm = Boolean(p.requires_confirm || targetInfo.requires_confirm);
  const actStyle = targetInfo.style === "primary" || targetInfo.style === "danger" ? targetInfo.style : null;
  const svcStateLabels = p.state_labels && typeof p.state_labels === "object" ? p.state_labels : null;
  const rlsLocks = card.actor && card.actor.rls_tags && typeof card.actor.rls_tags === "object" ? card.actor.rls_tags : {};

  if (phase === "form") {
    body.appendChild(
      buildSchemaForm({
        sessionId: sid,
        targetName,
        displayLabel,
        readonly: isReadonly,
        inputSchema: p.input_schema,
        initialParams: p.params || {},
        lockedFields: rlsLocks,
        description: targetInfo.description || "",
        requiresConfirm: reqConfirm,
        actionStyle: actStyle,
        mode: card.mode || "live",
      })
    );
    return;
  }

  const hasParams = p.params && Object.keys(p.params).length > 0;
  const hasSchemaProps = p.input_schema && p.input_schema.properties && Object.keys(p.input_schema.properties).length > 0;

  if (phase === "rejected" && (hasParams || hasSchemaProps)) {
    body.appendChild(
      buildSchemaForm({
        sessionId: sid,
        targetName,
        displayLabel,
        readonly: isReadonly,
        inputSchema: p.input_schema,
        initialParams: p.params || {},
        lockedFields: rlsLocks,
        description: targetInfo.description || "",
        requiresConfirm: reqConfirm,
        actionStyle: actStyle,
        mode: card.mode || "live",
      })
    );
    return;
  }

  if (hasParams) {
    body.appendChild(el("div", "oo-sec-title", "已填参数"));
    const grid = el("div", "oo-grid");
    const schemaProps = (p.input_schema && p.input_schema.properties) || {};
    const svcActorLabels = p.actor_labels && typeof p.actor_labels === "object" ? p.actor_labels : {};
    for (const [k, v] of orderedParamEntries(p.params, p.input_schema)) {
      const kv = el("div", "oo-kv");
      const pDesc = (schemaProps[k] && (schemaProps[k].description || schemaProps[k].title)) || "";
      const kLbl = formatFieldLabel(k, pDesc);
      kv.appendChild(el("div", "oo-kv-k", kLbl));
      const chLbls = (schemaProps[k] && schemaProps[k]["x-oo-choice-labels"]) || svcStateLabels;
      const mappedActor =
        typeof v === "string" && Object.prototype.hasOwnProperty.call(svcActorLabels, v)
          ? String(svcActorLabels[v])
          : null;
      const vTxt = mappedActor
        ? mappedActor
        : chLbls && typeof v === "string" && chLbls[v]
          ? String(chLbls[v])
          : ENUM_VALUE_FIELDS.has(k) && typeof v === "string"
            ? formatStatus(v, svcStateLabels)
            : formatValue(v, k, kLbl);
      kv.appendChild(el("div", "oo-kv-v", vTxt));
      grid.appendChild(kv);
    }
    body.appendChild(grid);
  }

  const isPublicSvcCard = Boolean(card.actor && card.actor.role === "__public__");
  const retFieldLabels = p.return_field_labels && typeof p.return_field_labels === "object" ? p.return_field_labels : {};
  const retChoiceLabels = p.return_choice_labels && typeof p.return_choice_labels === "object" ? p.return_choice_labels : {};
  const formatReturnCell = (key, rawVal, fieldLbl) => {
    const fMap = retChoiceLabels[key];
    if (fMap && typeof rawVal === "string" && Object.prototype.hasOwnProperty.call(fMap, rawVal)) {
      return fMap[rawVal];
    }
    if (ENUM_VALUE_FIELDS.has(key) && typeof rawVal === "string") {
      return formatStatus(rawVal, svcStateLabels);
    }
    return formatValue(rawVal, key, fieldLbl || "");
  };

  if ((hasParams || hasSchemaProps) && p.phase !== "committed") {
    const editBar = el("div", "oo-actions");
    const editBtn = el("button", "oo-btn", "✎ 修改参数重试");
    editBtn.type = "button";
    const editHost = el("div", "oo-inline-form-host");
    let isOpen = false;
    editBtn.addEventListener("click", () => {
      isOpen = !isOpen;
      clearNode(editHost);
      if (isOpen) {
        const fEl = buildSchemaForm({
          sessionId: sid,
          targetName,
          displayLabel,
          readonly: isReadonly,
          inputSchema: p.input_schema,
          initialParams: p.params || {},
          lockedFields: rlsLocks,
          description: targetInfo.description || "",
          requiresConfirm: reqConfirm,
          mode: card.mode || "live",
          onClose: () => {
            isOpen = false;
            clearNode(editHost);
          },
        });
        editHost.appendChild(fEl);
        if (typeof fEl.scrollIntoView === "function") fEl.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }
    });
    editBar.appendChild(editBtn);
    body.appendChild(editBar);
    body.appendChild(editHost);
  }

  const stagedOutbox = Array.isArray(p.staged_outbox) ? p.staged_outbox : [];
  const syncRejectOutcomes =
    phase === "committed"
      ? stagedOutbox
          .map((ob) => (ob && ob.outbox_result && typeof ob.outbox_result === "object" ? ob.outbox_result : null))
          .filter((r) => r && (r.rejected || String(r.outcome || "").startsWith("rejected")))
      : [];
  if (syncRejectOutcomes.length > 0 && !isPublicSvcCard) {
    for (const ro of syncRejectOutcomes) {
      const sumTxt = ro.summary || ro["处理结果"] || "对端明确拒收，已完成本地回滚/关单";
      body.appendChild(el("div", "oo-status-banner oo-status-err", `⚠ 同步联动回执：${sumTxt}`));
      const det = ro.details && typeof ro.details === "object" ? ro.details : ro;
      const detEntries = Object.entries(det).filter(
        ([dk, dv]) =>
          dv !== null && dv !== undefined && dv !== "" && !["outcome", "rejected", "summary", "details"].includes(dk)
      );
      if (detEntries.length > 0) {
        body.appendChild(el("div", "oo-sec-title", "同步联动最终结果（账本真实终态）"));
        const rGrid = el("div", "oo-grid");
        for (const [dk, dv] of detEntries) {
          const kv = el("div", "oo-kv");
          const dLbl = retFieldLabels[dk] || formatFieldLabel(dk);
          kv.appendChild(el("div", "oo-kv-k", dLbl));
          kv.appendChild(el("div", "oo-kv-v", formatReturnCell(dk, dv, dLbl)));
          rGrid.appendChild(kv);
        }
        body.appendChild(rGrid);
      }
    }
  }

  if (p.return_value !== null && p.return_value !== undefined) {
    const retStart = body.children.length;
    body.appendChild(
      el(
        "div",
        "oo-sec-title",
        syncRejectOutcomes.length > 0 ? "初始提交快照（已由上方同步联动结果冲正/更新）" : "执行结果"
      )
    );
    if (
      Array.isArray(p.return_value) &&
      p.return_value.length > 0 &&
      p.return_value.every((it) => it && typeof it === "object" && !Array.isArray(it))
    ) {
      const keys = Array.from(new Set(p.return_value.flatMap((it) => Object.keys(it))));
      const tbl = el("table", "oo-table");
      const thead = documentRef.createElement("thead");
      const trH = documentRef.createElement("tr");
      for (const k of keys) {
        const th = el("th", "", retFieldLabels[k] || formatFieldLabel(k));
        if (retFieldLabels[k]) th.title = retFieldLabels[k];
        trH.appendChild(th);
      }
      thead.appendChild(trH);
      tbl.appendChild(thead);
      const tbody = documentRef.createElement("tbody");
      for (const row of p.return_value) {
        const tr = documentRef.createElement("tr");
        for (const k of keys) {
          tr.appendChild(el("td", "", formatReturnCell(k, row[k], retFieldLabels[k] || "")));
        }
        tbody.appendChild(tr);
      }
      tbl.appendChild(tbody);
      const wrapTbl = el("div", "oo-table-wrap");
      wrapTbl.appendChild(tbl);
      body.appendChild(wrapTbl);
    } else if (typeof p.return_value === "object" && !Array.isArray(p.return_value)) {
      const scalarEntries = [];
      const nestedObjEntries = [];
      const tableEntries = [];
      for (const [k, v] of Object.entries(p.return_value)) {
        if (Array.isArray(v) && v.length > 0 && v.every((it) => it && typeof it === "object" && !Array.isArray(it))) {
          tableEntries.push([k, v]);
        } else if (v && typeof v === "object" && !Array.isArray(v)) {
          nestedObjEntries.push([k, v]);
        } else {
          scalarEntries.push([k, v]);
        }
      }
      if (scalarEntries.length > 0) {
        const grid = el("div", "oo-grid");
        for (const [k, v] of scalarEntries) {
          const kv = el("div", "oo-kv");
          const lbl = retFieldLabels[k] || formatFieldLabel(k);
          const kEl = el("div", "oo-kv-k", lbl);
          if (lbl !== k) kEl.title = lbl;
          kv.appendChild(kEl);
          kv.appendChild(el("div", "oo-kv-v", formatReturnCell(k, v, lbl)));
          grid.appendChild(kv);
        }
        body.appendChild(grid);
      }
      for (const [ok, objVal] of nestedObjEntries) {
        const entries = Object.entries(objVal).filter(([, ov]) => ov !== null && ov !== undefined && ov !== "");
        if (entries.length === 0) continue;
        body.appendChild(el("div", "oo-sec-title", retFieldLabels[ok] || formatFieldLabel(ok)));
        const subGrid = el("div", "oo-grid");
        for (const [sk, sv] of entries) {
          const kv = el("div", "oo-kv");
          const sLbl = retFieldLabels[sk] || formatFieldLabel(sk);
          kv.appendChild(el("div", "oo-kv-k", sLbl));
          kv.appendChild(el("div", "oo-kv-v", formatReturnCell(sk, sv, sLbl)));
          subGrid.appendChild(kv);
        }
        body.appendChild(subGrid);
      }
      for (const [tk, rows] of tableEntries) {
        body.appendChild(el("div", "oo-sec-title", `${retFieldLabels[tk] || formatFieldLabel(tk)}（${rows.length} 条）`));
        const cols = Array.from(new Set(rows.flatMap((it) => Object.keys(it))));
        const tbl = el("table", "oo-table oo-table-related");
        const thead = documentRef.createElement("thead");
        const trH = documentRef.createElement("tr");
        for (const ck of cols) trH.appendChild(el("th", "", retFieldLabels[ck] || formatFieldLabel(ck)));
        thead.appendChild(trH);
        tbl.appendChild(thead);
        const tbody = documentRef.createElement("tbody");
        for (const row of rows) {
          const tr = documentRef.createElement("tr");
          for (const ck of cols) tr.appendChild(el("td", "", formatReturnCell(ck, row[ck], retFieldLabels[ck] || "")));
          tbody.appendChild(tr);
        }
        tbl.appendChild(tbody);
        const wrapTbl = el("div", "oo-table-wrap");
        wrapTbl.appendChild(tbl);
        body.appendChild(wrapTbl);
      }
    } else if (Array.isArray(p.return_value) && p.return_value.length === 0) {
      body.appendChild(el("div", "oo-kv", "当前暂无符合条件的记录"));
    } else {
      body.appendChild(el("div", "oo-kv", formatValue(p.return_value)));
    }
    for (let i = retStart; i < body.children.length; i += 1) {
      body.children[i].setAttribute("data-oo-readonly-result", "1");
    }
  }

  if (stagedOutbox.length > 0 && !isPublicSvcCard) {
    const isSandboxCommitted = card.mode === "sandbox" && phase === "committed";
    const isSandboxPreview = card.mode === "sandbox" && phase === "dry_run_preview";
    if (isSandboxCommitted) {
      body.appendChild(
        el("div", "oo-banner", `🧪 沙盘演练模式：已自动熔断 ${stagedOutbox.length} 条外部系统写指令，未向真实外部系统写入任何单据。`)
      );
    } else if (isSandboxPreview) {
      body.appendChild(
        el("div", "oo-banner", `🧪 沙盘演练模式：确认提交后不会向真实外部系统写入，以下 ${stagedOutbox.length} 条外发指令将被自动熔断。`)
      );
    }
    const obTitle = isSandboxPreview
      ? `🧪 沙盘预演 · 即将自动熔断的外部指令（${stagedOutbox.length} 条 · 不会外写）`
      : phase === "dry_run_preview"
        ? `⚠ 即将外发的外部系统指令（${stagedOutbox.length} 条）`
        : isSandboxCommitted
          ? `🧪 已熔断的外部系统指令（${stagedOutbox.length} 条 · 仅沙盘记录）`
          : `外部系统指令队列（${stagedOutbox.length} 条）`;
    body.appendChild(el("div", "oo-sec-title", obTitle));
    for (const ob of stagedOutbox) {
      const obBox = el("div", "oo-outbox-card");
      const obHead = el("div", "oo-item-top");
      const svcDisp = ob.service_label || ob.target || ob.service_name || "外部系统";
      const opDisp = ob.operation_label || ob.operation || "";
      obHead.appendChild(el("span", "oo-badge oo-badge-warn", svcDisp));
      if (opDisp) obHead.appendChild(el("strong", "", opDisp));
      const hasIdemHead = Boolean(ob.idempotency_key || ob.call_id);
      if (hasIdemHead) obHead.appendChild(el("span", "oo-badge", `防重编号：${ob.idempotency_key || ob.call_id}`));
      const obPill = resolveOutboxStatusPill(ob, isSandboxCommitted);
      if (obPill) obHead.appendChild(el("span", obPill.cls, obPill.text));
      obBox.appendChild(obHead);
      if (ob.params && typeof ob.params === "object" && Object.keys(ob.params).length > 0) {
        const obParamLabels = ob.param_labels && typeof ob.param_labels === "object" ? ob.param_labels : {};
        const kv = el("div", "oo-kv oo-kv-badges");
        for (const [pk, pv] of Object.entries(ob.params)) {
          if (pv === null || pv === undefined || pv === "") continue;
          if (hasIdemHead && pk === "idempotency_key") continue;
          const pLbl = formatFieldLabel(pk, obParamLabels[pk] || retFieldLabels[pk] || "");
          if (Array.isArray(pv) && pv.length > 0 && pv.every((x) => x && typeof x === "object")) {
            const lineStrs = pv.slice(0, 5).map((ln) => {
              const nameKey = Object.keys(ln).find((k) => /(?:^name$|_name$|^title$|^label$)/i.test(k));
              const name = (nameKey && ln[nameKey]) || Object.values(ln).find((v) => typeof v === "string" && v.trim()) || "明细";
              const q = ln.qty ?? ln.quantity ?? "";
              const up = ln.unit_price ?? ln.price ?? "";
              const amt = ln.line_amount ?? ln.amount ?? "";
              if (q !== "" && up !== "") {
                const obSym = resolveCurrencySymbol(ln.currency || ob.params.currency || "");
                return `${name} × ${q} @ ${obSym}${up}${amt !== "" ? ` = ${obSym}${amt}` : ""}`;
              }
              return Object.entries(ln)
                .slice(0, 4)
                .map(([lk, lv]) => `${formatFieldLabel(lk, obParamLabels[lk] || "")}:${lv}`)
                .join(" ");
            });
            const more = pv.length > 5 ? ` 等共 ${pv.length} 行` : "";
            kv.appendChild(el("span", "oo-badge", `${pLbl}：${lineStrs.join("；")}${more}`));
          } else {
            kv.appendChild(el("span", "oo-badge", `${pLbl}：${formatReturnCell(pk, pv, pLbl)}`));
          }
        }
        if (kv.children.length > 0) obBox.appendChild(kv);
      }
      body.appendChild(obBox);
    }
  }

  const disp = Array.isArray(p.dispatched) ? p.dispatched : [];
  const roleLabels = p.role_labels && typeof p.role_labels === "object" ? p.role_labels : {};
  if (disp.length > 0 && !isPublicSvcCard) {
    body.appendChild(el("div", "oo-sec-title", `自动派发与下游执行状态（${disp.length}）`));
    for (const d of disp) {
      const wiSt = d.work_item_status || d.status || "";
      const stLabel = wiSt ? ` · ${formatStatus(wiSt)}` : "";
      const resSuffix = d.resolution ? `（${d.resolution}）` : "";
      const tgtDisp = formatRoleLabel(d.to_target, roleLabels);
      body.appendChild(el("div", "oo-kv", `${d.item_id} → 「${tgtDisp}」${stLabel}${resSuffix}`));
    }
  }

  const diffs = Array.isArray(p.diffs) ? p.diffs : [];
  if (diffs.length > 0 && !isPublicSvcCard) {
    body.appendChild(el("div", "oo-sec-title", `变动明细（${diffs.length} 项）`));
    const tbl = el("table", "oo-table oo-table-diff");
    const thead = documentRef.createElement("thead");
    const trH = documentRef.createElement("tr");
    for (const h of ["操作", "对象", "字段", "变更前 → 变更后"]) trH.appendChild(el("th", "", h));
    thead.appendChild(trH);
    tbl.appendChild(thead);
    const tbody = documentRef.createElement("tbody");
    for (const d of diffs) {
      const changes =
        Array.isArray(d.changes) && d.changes.length > 0 ? d.changes : [{ field: "—", before: null, after: null, masked: false }];
      for (const ch of changes) {
        const tr = documentRef.createElement("tr");
        tr.appendChild(el("td", "", DIFF_OP_LABELS[d.op] || d.op || "修改"));
        const dispObjType = formatEntityLabel(d.entity_type, { [d.entity_type]: d.entity_label });
        tr.appendChild(el("td", "oo-cell-wrap", `${dispObjType} · ${d.entity_id}`));
        const dispField = formatFieldLabel(ch.field, ch.label);
        const tdField = el("td", "", ch.masked ? `🔒 ${dispField}` : dispField);
        if (ch.field && dispField !== ch.field) tdField.title = ch.field;
        tr.appendChild(tdField);
        const tdVal = el("td", "oo-cell-wrap oo-diff-cell");
        const dStateLabels =
          d.state_labels && typeof d.state_labels === "object" && Object.keys(d.state_labels).length > 0
            ? d.state_labels
            : svcStateLabels;
        const dFieldChoices = d.choice_labels && d.choice_labels[ch.field] ? d.choice_labels[ch.field] : null;
        const svcActorLabels = p.actor_labels && typeof p.actor_labels === "object" ? p.actor_labels : {};
        const fmtDiffVal = (raw) => {
          if (dFieldChoices && raw !== null && raw !== undefined && dFieldChoices[String(raw)]) {
            return String(dFieldChoices[String(raw)]);
          }
          if (ch.field === "status") return formatStatus(raw, dStateLabels);
          if (typeof raw === "string" && raw) {
            if (ch.field === "from_role" || ch.field === "reply_role" || ch.field === "to_target") {
              return formatRoleLabel(raw, roleLabels);
            }
            if (Object.prototype.hasOwnProperty.call(svcActorLabels, raw)) {
              return String(svcActorLabels[raw]);
            }
            if (/^(?:human|organ|agent_ext|mailbox|m0):/.test(raw)) {
              return formatRoleLabel(raw.split(":")[1] || raw, roleLabels);
            }
          }
          return formatValue(raw, ch.field, dispField);
        };
        const beforeStr = fmtDiffVal(ch.before);
        const afterStr = fmtDiffVal(ch.after);
        if (d.op === "CREATE") {
          tdVal.appendChild(el("span", "oo-diff-add", afterStr));
        } else if (d.op === "DELETE") {
          tdVal.appendChild(el("span", "oo-diff-del", beforeStr));
        } else {
          tdVal.appendChild(el("span", "oo-diff-del", beforeStr));
          tdVal.appendChild(el("span", "oo-diff-arrow", "→"));
          tdVal.appendChild(el("span", "oo-diff-add", afterStr));
        }
        tr.appendChild(tdVal);
        tbody.appendChild(tr);
      }
    }
    tbl.appendChild(tbody);
    const diffWrap = el("div", "oo-table-wrap");
    diffWrap.appendChild(tbl);
    body.appendChild(diffWrap);
  }
}
