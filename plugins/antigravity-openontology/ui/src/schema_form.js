/**
 * OpenOntology M0 Schema Form Builder (extracted from renderer.js).
 *
 * Pure DOM schema-driven form renderer supporting Ref dropdowns, auto-generated PKs,
 * multi-row list[Value] line-item tables with live Decimal subtotal/tax, masked retry,
 * datetime-local timezone conversion, advanced collapsible params, and attachment upload hooks.
 */

import { clearStaleReadonlyResult } from "./workbench_dashboard.js";
import {
  COUNT_FIELD_RE,
  DECIMAL_STR_RE,
  LONG_TEXT_FIELD_RE,
  RATE_FIELD_RE,
  _formatScaledDecimal,
  _parseScaledDecimal,
  formatActionLabel,
  formatEntityLabel,
  formatFieldLabel,
  formatStatus,
  inferSchemaFromParams,
  resolveArrayItemObjectSchema,
  resolveCurrencySymbol,
  resolvePropType,
  splitServiceTarget,
} from "./formatters.js";

export function buildSchemaFormWithCtx(
  ctx,
  {
    sessionId,
    targetName,
    displayLabel,
    readonly,
    inputSchema,
    initialParams,
    lockedFields,
    description,
    requiresConfirm = false,
    actionStyle = null,
    mode = "live",
    onClose,
  }
) {
  const { documentRef, root, state, el, invokeServerTool, executeWriteAction, renderAttachmentInput } = ctx;
  const schema =
    inputSchema && inputSchema.properties && Object.keys(inputSchema.properties).length > 0
      ? inputSchema
      : inferSchemaFromParams(initialParams);
  const props = schema.properties || {};
  const requiredSet = new Set(Array.isArray(schema.required) ? schema.required : []);
  const locked = lockedFields && typeof lockedFields === "object" ? lockedFields : {};
  const init = { ...(initialParams && typeof initialParams === "object" ? initialParams : {}), ...locked };

  const form = el("form", "oo-form");
  form.setAttribute("data-oo-form-target", targetName);
  form.addEventListener("input", () => {
    state.isFormDirty = true;
  });
  form.addEventListener("change", () => {
    state.isFormDirty = true;
  });

  const niceLabel = displayLabel || formatActionLabel(targetName, description);
  const head = el("div", "oo-form-head");
  head.appendChild(el("span", "", `${readonly ? "🔍 查询条件" : "⚡ 填写信息"} · ${niceLabel}`));
  if (description && description !== niceLabel && description !== targetName && !description.includes("->")) {
    head.appendChild(el("span", "oo-badge", description));
  }
  form.appendChild(head);

  const grid = el("div", "oo-form-grid");
  const advGrid = el("div", "oo-form-grid");
  const controls = new Map();
  const hiddenLockedValues = {};
  let advCount = 0;
  const errBox = el("div", "oo-form-err", "");
  errBox.style.display = "none";
  const clearFormErr = () => {
    errBox.textContent = "";
    errBox.style.display = "none";
  };

  for (const [fname, fschema] of Object.entries(props)) {
    const isLocked = fname in locked && locked[fname] !== undefined && locked[fname] !== null;
    if (isLocked && typeof onClose === "function") {
      hiddenLockedValues[fname] = locked[fname];
      continue;
    }
    const fieldBox = el("div", "oo-field");
    const lbl = documentRef.createElement("label");
    const rawDescOrTitle =
      (fschema && fschema.description && /[\u4e00-\u9fff]/.test(String(fschema.description)) && String(fschema.description)) ||
      (fschema && fschema.title && /[\u4e00-\u9fff]/.test(String(fschema.title)) && String(fschema.title)) ||
      "";
    const cleanRawTitle = rawDescOrTitle
      ? rawDescOrTitle.split(/[：:。，,\n]/)[0].replace(/[（(][^）)]*[）)]?/g, "").trim()
      : "";
    const fieldTitle = cleanRawTitle ? cleanRawTitle.slice(0, 16) : formatFieldLabel(fname);
    lbl.textContent = fieldTitle;
    lbl.title = rawDescOrTitle || fname;
    if (requiredSet.has(fname)) lbl.appendChild(el("span", "oo-req", "*"));
    if (isLocked) lbl.appendChild(el("span", "oo-badge oo-badge-mask", "🔒 已锁定"));
    if (fschema && fschema["x-oo-auto-generated"]) lbl.appendChild(el("span", "oo-badge", "自动生成"));
    fieldBox.appendChild(lbl);

    const ftype = resolvePropType(fschema);
    const isAttachmentField = Boolean(
      fschema &&
        (fschema["x-oo-attachment"] ||
          fschema.format === "oo-attachment" ||
          (Array.isArray(fschema.anyOf) && fschema.anyOf.some((s) => s && (s["x-oo-attachment"] || s.format === "oo-attachment"))))
    );
    const itemObjSchema = resolveArrayItemObjectSchema(fschema, schema);
    const isMaskedField = Boolean(fschema && fschema["x-oo-masked"]);
    const rawInitCandidate = fname in init ? init[fname] : fschema.default;
    const maskedRedactedInit = isMaskedField && rawInitCandidate === "***";
    const draftCtx = state && state._lastSubmittedFormDraft;
    const restoredMaskedDraft =
      maskedRedactedInit &&
      draftCtx &&
      draftCtx.sessionId === (sessionId || state.activeSessionId) &&
      draftCtx.action === targetName &&
      draftCtx.params &&
      Object.prototype.hasOwnProperty.call(draftCtx.params, fname) &&
      draftCtx.params[fname] !== "***"
        ? draftCtx.params[fname]
        : "";
    const rawInit = maskedRedactedInit ? restoredMaskedDraft : rawInitCandidate;

    if (isAttachmentField && typeof renderAttachmentInput === "function") {
      fieldBox.className = "oo-field oo-field-wide";
      const attHandle = renderAttachmentInput({
        fname,
        fieldTitle,
        initialValue: rawInit,
        disabled: isLocked,
        sessionId: sessionId || state.activeSessionId,
      });
      fieldBox.appendChild(attHandle.node);
      controls.set(fname, {
        ctrl: attHandle.node,
        ftype: "attachment",
        required: requiredSet.has(fname),
        label: fieldTitle,
        getValue: attHandle.getValue,
      });
      grid.appendChild(fieldBox);
      continue;
    }

    if (itemObjSchema) {
      fieldBox.className = "oo-field oo-field-wide";
      const itemProps = itemObjSchema.properties || {};
      const itemReqSet = new Set(Array.isArray(itemObjSchema.required) ? itemObjSchema.required : []);
      const editorWrap = el("div", "oo-line-editor");
      editorWrap.setAttribute("data-oo-line-editor", fname);

      const tbl = el("table", "oo-table oo-line-table");
      const thead = documentRef.createElement("thead");
      const trH = documentRef.createElement("tr");
      for (const [subK, subS] of Object.entries(itemProps)) {
        let subLabel = subK;
        if (subS && subS.description && /[\u4e00-\u9fff]/.test(String(subS.description))) {
          const rawD = String(subS.description).split(/[：:。，,\n]/)[0].trim();
          subLabel = rawD.replace(/[（(][^）)]*[）)]?/g, "").trim().slice(0, 12) || rawD.slice(0, 12);
        }
        const th = el("th", "", subLabel + (itemReqSet.has(subK) ? " *" : ""));
        th.title = (subS && subS.description) || subK;
        trH.appendChild(th);
      }
      trH.appendChild(el("th", "", "操作"));
      thead.appendChild(trH);
      tbl.appendChild(thead);

      const tbody = documentRef.createElement("tbody");
      const rowEntries = [];
      const qtyKey =
        Object.keys(itemProps).find(
          (k) =>
            /^(?:qty|quantity|count|num|units|pieces)$/i.test(k) ||
            /^(?:qty|quantity)_/i.test(k) ||
            /_(?:qty|quantity|count|units|pieces)$/i.test(k)
        ) ||
        Object.keys(itemProps).find((k) => {
          const sc = itemProps[k];
          if (!sc || typeof sc !== "object") return false;
          const t = resolvePropType(sc);
          if (t !== "integer" && t !== "number" && t !== "decimal") return false;
          const desc = String(sc.description || sc.title || "");
          return /(?:数量|吨数|件数|台数|套数|重量)/.test(desc) && !/(?:单价|价格|金额|税率|费率|合计)/.test(desc);
        }) ||
        null;
      const priceKey = Object.keys(itemProps).find((k) => /(unit_price|price|unit_cost|unit_fee)/i.test(k) && !RATE_FIELD_RE.test(k));
      const taxKey = Object.keys(itemProps).find((k) => /^(?:tax_amount|vat_amount|tax)$/i.test(k) || /_tax_amount$/i.test(k));
      const taxRateKey = Object.keys(itemProps).find((k) => /(?:^tax_rate$|_tax_rate$|^vat_rate$|^rate$)/i.test(k));
      const amountKey =
        Object.keys(itemProps).find(
          (k) =>
            k !== taxKey &&
            k !== taxRateKey &&
            /(?:amount|subtotal|net_value|unit_price|price|cost|fee|total)/i.test(k) &&
            !RATE_FIELD_RE.test(k) &&
            !COUNT_FIELD_RE.test(k)
        ) || null;
      const summaryLine = el("div", "oo-line-summary", "");

      const currencySym = resolveCurrencySymbol(init.currency || (fschema && fschema["x-oo-currency"]) || "");
      const updateLineSummary = () => {
        if (rowEntries.length === 0) {
          summaryLine.textContent = "共 0 行明细";
          return;
        }
        if (qtyKey && priceKey) {
          let amtScaled = 0n;
          let taxScaled = 0n;
          for (const re of rowEntries) {
            const q = _parseScaledDecimal(re.cellCtrls.get(qtyKey)?.ctrl?.value ?? "0", 4);
            const p = _parseScaledDecimal(re.cellCtrls.get(priceKey)?.ctrl?.value ?? "0", 4);
            let lineScaled = 0n;
            if (q !== null && p !== null && q > 0n && p > 0n) {
              lineScaled = (q * p) / 10000n;
              amtScaled += lineScaled;
            }
            if (taxKey) {
              const t = _parseScaledDecimal(re.cellCtrls.get(taxKey)?.ctrl?.value ?? "0", 4);
              if (t !== null) taxScaled += t;
            } else if (taxRateKey && lineScaled > 0n) {
              const r = _parseScaledDecimal(re.cellCtrls.get(taxRateKey)?.ctrl?.value ?? "0", 4);
              if (r !== null && r > 0n) {
                taxScaled += (lineScaled * r + 5000n) / 10000n;
              }
            }
          }
          if (taxKey || taxRateKey) {
            const grand = amtScaled + taxScaled;
            summaryLine.textContent = `共 ${rowEntries.length} 行明细 · 不含税合计：${currencySym}${_formatScaledDecimal(amtScaled, 4)} · 预估税额：${currencySym}${_formatScaledDecimal(taxScaled, 4)} · 价税合计：${currencySym}${_formatScaledDecimal(grand, 4)}`;
          } else {
            summaryLine.textContent = `共 ${rowEntries.length} 行明细 · 预估合计：${currencySym}${_formatScaledDecimal(amtScaled, 4)}`;
          }
        } else if (amountKey) {
          let amtScaled = 0n;
          let taxScaled = 0n;
          for (const re of rowEntries) {
            const a = _parseScaledDecimal(re.cellCtrls.get(amountKey)?.ctrl?.value ?? "0", 4);
            if (a !== null) amtScaled += a;
            if (taxKey) {
              const t = _parseScaledDecimal(re.cellCtrls.get(taxKey)?.ctrl?.value ?? "0", 4);
              if (t !== null) taxScaled += t;
            } else if (taxRateKey && a !== null) {
              const r = _parseScaledDecimal(re.cellCtrls.get(taxRateKey)?.ctrl?.value ?? "0", 4);
              if (r !== null && r > 0n) {
                taxScaled += (a * r + 5000n) / 10000n;
              }
            }
          }
          if (taxKey || taxRateKey) {
            const grand = amtScaled + taxScaled;
            summaryLine.textContent = `共 ${rowEntries.length} 行明细 · 不含税合计：${currencySym}${_formatScaledDecimal(amtScaled, 4)} · 预估税额：${currencySym}${_formatScaledDecimal(taxScaled, 4)} · 价税合计：${currencySym}${_formatScaledDecimal(grand, 4)}`;
          } else {
            summaryLine.textContent = `共 ${rowEntries.length} 行明细 · 预估合计：${currencySym}${_formatScaledDecimal(amtScaled, 4)}`;
          }
        } else {
          summaryLine.textContent = `共 ${rowEntries.length} 行明细`;
        }
      };

      const addLineRow = (seedObj = {}) => {
        clearFormErr();
        const tr = documentRef.createElement("tr");
        const cellCtrls = new Map();
        for (const [subK, subS] of Object.entries(itemProps)) {
          const td = documentRef.createElement("td");
          const subType = resolvePropType(subS);
          const subChoiceLabels = (subS && subS["x-oo-choice-labels"]) || null;
          let subCtrl;
          if (subType === "ref_select") {
            subCtrl = el("select", "oo-input oo-line-input");
            const opts = subS["x-oo-options"] || [];
            const hasSeed = seedObj && seedObj[subK] !== undefined && seedObj[subK] !== null && String(seedObj[subK]) !== "";
            const autoSelectSoleSub = !hasSeed && itemReqSet.has(subK) && opts.length === 1;
            if (!autoSelectSoleSub) {
              const blank = el("option", "", "-- 请选择 --");
              blank.value = "";
              subCtrl.appendChild(blank);
            }
            for (const item of opts) {
              const o = el("option", "", String(item.label || item.value));
              o.value = String(item.value);
              if (item.meta && item.meta.unit_price !== undefined) o.dataset.ooUnitPrice = String(item.meta.unit_price);
              if ((hasSeed && String(seedObj[subK]) === String(item.value)) || autoSelectSoleSub) {
                o.selected = true;
                subCtrl.value = String(item.value);
              }
              subCtrl.appendChild(o);
            }
            subCtrl.addEventListener("change", () => {
              const sel = subCtrl.options && subCtrl.options[subCtrl.selectedIndex];
              const autoP = sel && sel.dataset ? sel.dataset.ooUnitPrice : "";
              const pEntry = priceKey ? cellCtrls.get(priceKey) : null;
              if (autoP && pEntry && pEntry.ctrl && (!pEntry.ctrl.value.trim() || pEntry.ctrl.dataset.ooAutoPrice === pEntry.ctrl.value.trim())) {
                pEntry.ctrl.value = autoP;
                pEntry.ctrl.dataset.ooAutoPrice = autoP;
                updateLineSummary();
              }
            });
          } else if (subType === "enum") {
            subCtrl = el("select", "oo-input oo-line-input");
            for (const ov of subS.enum) {
              const o = el("option", "", formatStatus(ov, subChoiceLabels));
              o.value = String(ov);
              if (seedObj && seedObj[subK] !== undefined && String(seedObj[subK]) === String(ov)) o.selected = true;
              subCtrl.appendChild(o);
            }
          } else {
            subCtrl = el("input", "oo-input oo-line-input");
            if (subType === "decimal") {
              subCtrl.type = "text";
              subCtrl.setAttribute("inputmode", "decimal");
            } else {
              subCtrl.type = subType === "integer" || subType === "number" ? "number" : "text";
              if (subType === "integer") subCtrl.step = "1";
              else if (subType === "number") subCtrl.step = "any";
            }
            const initCell = seedObj && seedObj[subK] !== undefined ? seedObj[subK] : subS.default;
            if (initCell !== undefined && initCell !== null) subCtrl.value = String(initCell);
            if (subS && subS.description) subCtrl.placeholder = String(subS.description);
          }
          subCtrl.setAttribute("data-oo-sub-field", subK);
          if (subK === qtyKey || subK === priceKey || subK === amountKey || subK === taxKey || subK === taxRateKey) {
            subCtrl.addEventListener("input", () => updateLineSummary());
            subCtrl.addEventListener("change", () => updateLineSummary());
          }
          if (isLocked) subCtrl.disabled = true;
          cellCtrls.set(subK, { ctrl: subCtrl, ftype: subType, required: itemReqSet.has(subK), label: subS.description || subK });
          td.appendChild(subCtrl);
          tr.appendChild(td);
        }
        const tdAct = documentRef.createElement("td");
        const delBtn = el("button", "oo-btn oo-btn-danger", "删除");
        delBtn.type = "button";
        delBtn.disabled = isLocked;
        const entryObj = { tr, cellCtrls };
        delBtn.addEventListener("click", () => {
          const idx = rowEntries.indexOf(entryObj);
          if (idx >= 0) rowEntries.splice(idx, 1);
          tr.remove();
          clearFormErr();
          updateLineSummary();
        });
        tdAct.appendChild(delBtn);
        tr.appendChild(tdAct);
        tbody.appendChild(tr);
        rowEntries.push(entryObj);
        updateLineSummary();
      };

      const isNullableArr = Array.isArray(fschema.anyOf) && fschema.anyOf.some((s) => s && s.type === "null");
      const isOptionalArray =
        !requiredSet.has(fname) ||
        isNullableArr ||
        fschema.default === null ||
        (Array.isArray(fschema.default) && fschema.default.length === 0);
      const seedRows = Array.isArray(rawInit) && rawInit.length > 0 ? rawInit : isOptionalArray ? [] : [{}];
      for (const sr of seedRows) addLineRow(sr && typeof sr === "object" ? sr : {});
      updateLineSummary();
      tbl.appendChild(tbody);
      const tblWrap = el("div", "oo-table-wrap");
      tblWrap.appendChild(tbl);
      editorWrap.appendChild(tblWrap);
      editorWrap.appendChild(summaryLine);

      if (!isLocked) {
        const addBar = el("div", "oo-actions");
        const addBtn = el("button", "oo-btn", "+ 添加明细行");
        addBtn.type = "button";
        addBtn.setAttribute("data-oo-add-line", fname);
        addBtn.addEventListener("click", () => addLineRow({}));
        addBar.appendChild(addBtn);
        editorWrap.appendChild(addBar);
      }

      controls.set(fname, {
        ctrl: editorWrap,
        ftype: "object_array",
        required: requiredSet.has(fname) && !isOptionalArray,
        optional: isOptionalArray,
        label: fieldTitle,
        rowEntries,
      });
      fieldBox.appendChild(editorWrap);
      grid.appendChild(fieldBox);
      continue;
    }

    let ctrl;
    if (ftype === "ref_select") {
      ctrl = el("select", "oo-input");
      const opts = fschema["x-oo-options"] || [];
      const hasMatch = rawInit !== undefined && rawInit !== null && opts.some((o) => String(o.value) === String(rawInit));
      const autoSelectSole = !hasMatch && requiredSet.has(fname) && opts.length === 1;
      if (!hasMatch && !autoSelectSole) {
        const curHint = fschema["x-oo-current-value"] ? `（当前：${fschema["x-oo-current-value"]}）` : "";
        const blankOpt = el("option", "", `-- 请选择${curHint} --`);
        blankOpt.value = "";
        blankOpt.selected = true;
        ctrl.appendChild(blankOpt);
      }
      for (const item of opts) {
        const opt = el("option", "", String(item.label || item.value));
        opt.value = String(item.value);
        if ((rawInit !== undefined && rawInit !== null && String(rawInit) === String(item.value)) || autoSelectSole) {
          opt.selected = true;
          ctrl.value = String(item.value);
        }
        ctrl.appendChild(opt);
      }
      if (isLocked) ctrl.disabled = true;
    } else if (ftype === "enum") {
      ctrl = el("select", "oo-input");
      const chLabels = (fschema && fschema["x-oo-choice-labels"]) || null;
      for (const optVal of fschema.enum) {
        const opt = el("option", "", formatStatus(optVal, chLabels));
        opt.value = String(optVal);
        if (rawInit !== undefined && String(rawInit) === String(optVal)) opt.selected = true;
        ctrl.appendChild(opt);
      }
      if (isLocked) ctrl.disabled = true;
    } else if (ftype === "boolean") {
      ctrl = el("input", "oo-checkbox");
      ctrl.type = "checkbox";
      ctrl.checked = Boolean(rawInit);
      if (isLocked) ctrl.disabled = true;
    } else if (ftype === "decimal") {
      ctrl = el("input", "oo-input");
      ctrl.type = "text";
      ctrl.setAttribute("inputmode", "decimal");
      if (rawInit !== undefined && rawInit !== null) ctrl.value = String(rawInit);
      if (isLocked) {
        ctrl.readOnly = true;
        ctrl.setAttribute("readonly", "readonly");
      }
    } else if (ftype === "integer" || ftype === "number") {
      ctrl = el("input", "oo-input");
      ctrl.type = "number";
      ctrl.step = ftype === "integer" ? "1" : "any";
      if (rawInit !== undefined && rawInit !== null) ctrl.value = String(rawInit);
      if (isLocked) {
        ctrl.readOnly = true;
        ctrl.setAttribute("readonly", "readonly");
      }
    } else {
      const isDateTimeField = Boolean(
        fschema &&
          (fschema.format === "date-time" ||
            (Array.isArray(fschema.anyOf) && fschema.anyOf.some((s) => s && s.format === "date-time")))
      );
      const initText =
        rawInit !== undefined && rawInit !== null
          ? typeof rawInit === "object"
            ? JSON.stringify(rawInit)
            : String(rawInit)
          : "";
      if (isDateTimeField && !isLocked) {
        ctrl = el("input", "oo-input");
        ctrl.type = "datetime-local";
        if (initText) {
          const hasTz = /(?:Z|[+-]\d{2}:?\d{2})$/.test(initText);
          if (hasTz) {
            const dtObj = new Date(initText);
            if (!Number.isNaN(dtObj.getTime())) {
              const pad = (n) => String(n).padStart(2, "0");
              ctrl.value = `${dtObj.getFullYear()}-${pad(dtObj.getMonth() + 1)}-${pad(dtObj.getDate())}T${pad(dtObj.getHours())}:${pad(dtObj.getMinutes())}`;
            }
          }
          if (!ctrl.value) {
            const mDt = initText.match(/^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})/);
            ctrl.value = mDt ? `${mDt[1]}T${mDt[2]}` : initText;
          }
        }
      } else {
        const useTextarea = !isLocked && (LONG_TEXT_FIELD_RE.test(fname) || initText.length > 24);
        if (useTextarea) {
          fieldBox.className = "oo-field oo-field-wide";
          ctrl = el("textarea", "oo-input oo-textarea");
          ctrl.rows = 3;
          if (initText) ctrl.value = initText;
        } else {
          ctrl = el("input", "oo-input");
          ctrl.type = "text";
          if (initText) ctrl.value = initText;
        }
      }
      if (isLocked) {
        ctrl.readOnly = true;
        ctrl.setAttribute("readonly", "readonly");
      }
    }
    ctrl.name = fname;
    ctrl.setAttribute("data-oo-field", fname);
    if ((ctrl.tagName === "INPUT" && ctrl.type !== "checkbox") || ctrl.tagName === "TEXTAREA") {
      if (fschema && fschema["x-oo-auto-generated"]) {
        const rawPfx = String(fschema["x-oo-auto-prefix"] || "")
          .replace(/\{YYYY\}/g, "2026")
          .replace(/\{YY\}/g, "26")
          .replace(/\{MM\}/g, "01");
        const stem = rawPfx ? (rawPfx.endsWith("-") || rawPfx.endsWith("_") ? rawPfx : `${rawPfx}-`) : "";
        const pfx = stem ? `${stem}001` : "自动编号";
        ctrl.placeholder = `留空则系统自动生成（如 ${pfx}）`;
      } else if (maskedRedactedInit) {
        ctrl.placeholder = "为保障数据安全，请重新输入新值";
      } else if (fschema && fschema["x-oo-ref-entity"] && (!fschema["x-oo-options"] || fschema["x-oo-options"].length === 0)) {
        const isCurPublic = Boolean(state.currentCard && state.currentCard.actor && state.currentCard.actor.role === "__public__");
        const curEntLabels = (state.currentCard && state.currentCard.payload && state.currentCard.payload.entity_labels) || {};
        const refLabelRaw = formatEntityLabel(fschema["x-oo-ref-entity"], curEntLabels);
        const refLabel = /^[A-Za-z][A-Za-z0-9_]*$/.test(String(refLabelRaw || "")) ? fieldTitle : refLabelRaw;
        ctrl.placeholder = isCurPublic
          ? "请输入编号（可先通过上方公开查询获取或联系对接人员）"
          : `当前暂无可用的${refLabel}，请先在工作台新增或直接填写编号`;
      } else if (fschema && fschema["x-oo-current-value"]) {
        ctrl.placeholder = `当前值：${fschema["x-oo-current-value"]}，请输入新${fieldTitle}`;
      } else if (fschema && fschema.description) {
        ctrl.placeholder = `请输入${fieldTitle}`;
      }
    }
    controls.set(fname, { ctrl, ftype, required: requiredSet.has(fname), label: fieldTitle });
    fieldBox.appendChild(ctrl);
    const isAdv = Boolean(
      fschema &&
        fschema["x-oo-advanced"] &&
        !requiredSet.has(fname) &&
        !isLocked &&
        (rawInit === undefined || rawInit === null || rawInit === "")
    );
    if (isAdv) {
      advGrid.appendChild(fieldBox);
      advCount += 1;
    } else {
      grid.appendChild(fieldBox);
    }
  }
  form.appendChild(grid);
  if (advCount > 0) {
    const advWrap = el("div", "oo-adv-wrap");
    const advToggle = el("button", "oo-btn oo-adv-toggle", `⚙ 高级选项（可选，${advCount} 项） ▸`);
    advToggle.type = "button";
    advGrid.style.display = "none";
    advGrid.className = "oo-form-grid oo-adv-grid";
    let advOpen = false;
    advToggle.addEventListener("click", () => {
      advOpen = !advOpen;
      advGrid.style.display = advOpen ? "" : "none";
      advToggle.textContent = `⚙ 高级选项（可选，${advCount} 项） ${advOpen ? "▾" : "▸"}`;
    });
    advWrap.append(advToggle, advGrid);
    form.appendChild(advWrap);
  }

  form.appendChild(errBox);

  const bar = el("div", "oo-actions");
  const isDangerStyle = actionStyle ? actionStyle === "danger" : Boolean(requiresConfirm);
  const submitLabel = readonly
    ? "执行查询"
    : requiresConfirm
      ? isDangerStyle
        ? "⚠ 预演并确认"
        : "✓ 预演并确认"
      : mode === "sandbox"
        ? "✓ 沙盘提交"
        : "✓ 提交";
  const submitBtn = el("button", isDangerStyle ? "oo-btn oo-btn-danger" : "oo-btn oo-btn-primary", submitLabel);
  submitBtn.type = "submit";
  bar.appendChild(submitBtn);
  let wantPreviewOnly = Boolean(requiresConfirm);
  if (!readonly && !requiresConfirm) {
    const previewBtn = el("button", "oo-btn", "预览结果");
    previewBtn.type = "button";
    previewBtn.setAttribute("data-oo-preview-btn", "true");
    previewBtn.addEventListener("click", () => {
      wantPreviewOnly = true;
      if (typeof form.requestSubmit === "function") form.requestSubmit();
      else if (form.dispatchEvent) form.dispatchEvent(new Event("submit", { cancelable: true }));
    });
    bar.appendChild(previewBtn);
  }
  if (typeof onClose === "function") {
    const closeBtn = el("button", "oo-btn", "收起");
    closeBtn.type = "button";
    closeBtn.addEventListener("click", () => onClose());
    bar.appendChild(closeBtn);
  }
  form.appendChild(bar);

  form.addEventListener("submit", async (ev) => {
    if (ev && typeof ev.preventDefault === "function") ev.preventDefault();
    if (readonly) {
      for (const n of root.querySelectorAll('[data-oo-readonly-result="1"]')) n.remove();
    }
    const doPreviewOnly = wantPreviewOnly || Boolean(requiresConfirm);
    wantPreviewOnly = Boolean(requiresConfirm);
    errBox.style.display = "none";
    errBox.textContent = "";
    const values = { ...hiddenLockedValues };
    for (const [fname, meta] of controls.entries()) {
      if (meta.ftype === "attachment" && typeof meta.getValue === "function") {
        const attVal = meta.getValue();
        if (!attVal) {
          if (meta.required) {
            errBox.textContent = `请上传必填附件：${meta.label}`;
            errBox.style.display = "";
            return;
          }
          continue;
        }
        values[fname] = attVal;
        continue;
      }
      if (meta.ftype === "object_array") {
        const arrOut = [];
        for (let rIdx = 0; rIdx < meta.rowEntries.length; rIdx += 1) {
          const cellEntries = [...meta.rowEntries[rIdx].cellCtrls.entries()];
          if (meta.optional && cellEntries.every(([, sm]) => String(sm.ctrl.value ?? "").trim() === "")) {
            continue;
          }
          const rowObj = {};
          let rowHasAny = false;
          for (const [subK, sm] of cellEntries) {
            const sRaw = String(sm.ctrl.value ?? "").trim();
            if (sRaw === "") {
              if (sm.required) {
                errBox.textContent = `${meta.label} 第 ${rIdx + 1} 行缺少必填项：${sm.label}`;
                errBox.style.display = "";
                return;
              }
              continue;
            }
            rowHasAny = true;
            if (sm.ftype === "integer") {
              const n = parseInt(sRaw, 10);
              if (Number.isNaN(n)) {
                errBox.textContent = `${meta.label} 第 ${rIdx + 1} 行「${sm.label}」必须填写整数`;
                errBox.style.display = "";
                return;
              }
              rowObj[subK] = n;
            } else if (sm.ftype === "decimal") {
              if (!DECIMAL_STR_RE.test(sRaw)) {
                errBox.textContent = `${meta.label} 第 ${rIdx + 1} 行「${sm.label}」必须填写合法数字`;
                errBox.style.display = "";
                return;
              }
              rowObj[subK] = sRaw;
            } else if (sm.ftype === "number") {
              const n = parseFloat(sRaw);
              if (Number.isNaN(n)) {
                errBox.textContent = `${meta.label} 第 ${rIdx + 1} 行「${sm.label}」必须填写数字`;
                errBox.style.display = "";
                return;
              }
              rowObj[subK] = n;
            } else {
              rowObj[subK] = sRaw;
            }
          }
          if (rowHasAny) arrOut.push(rowObj);
        }
        if (arrOut.length === 0 && meta.required) {
          errBox.textContent = `请至少填写一条「${meta.label}」`;
          errBox.style.display = "";
          return;
        }
        values[fname] = arrOut;
        continue;
      }
      if (meta.ftype === "boolean") {
        values[fname] = Boolean(meta.ctrl.checked);
        continue;
      }
      const rawStr = String(meta.ctrl.value ?? "").trim();
      if (rawStr === "") {
        if (meta.required) {
          errBox.textContent = `请填写必填项：${meta.label}`;
          errBox.style.display = "";
          return;
        }
        continue;
      }
      if (meta.ctrl.type === "datetime-local" && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?$/.test(rawStr)) {
        const localDt = new Date(rawStr);
        if (!Number.isNaN(localDt.getTime())) {
          const offMin = -localDt.getTimezoneOffset();
          const sign = offMin >= 0 ? "+" : "-";
          const absM = Math.abs(offMin);
          const hh = String(Math.floor(absM / 60)).padStart(2, "0");
          const mm = String(absM % 60).padStart(2, "0");
          const withSec = rawStr.length === 16 ? `${rawStr}:00` : rawStr;
          values[fname] = `${withSec}${sign}${hh}:${mm}`;
          continue;
        }
      }
      if (meta.ftype === "integer") {
        const parsed = parseInt(rawStr, 10);
        if (Number.isNaN(parsed)) {
          errBox.textContent = `${meta.label} 必须填写整数`;
          errBox.style.display = "";
          return;
        }
        values[fname] = parsed;
      } else if (meta.ftype === "decimal") {
        if (!DECIMAL_STR_RE.test(rawStr)) {
          errBox.textContent = `${meta.label} 必须填写合法数字`;
          errBox.style.display = "";
          return;
        }
        values[fname] = rawStr;
      } else if (meta.ftype === "number") {
        const parsed = parseFloat(rawStr);
        if (Number.isNaN(parsed)) {
          errBox.textContent = `${meta.label} 必须填写数字`;
          errBox.style.display = "";
          return;
        }
        values[fname] = parsed;
      } else if (meta.ftype === "object" || meta.ftype === "array") {
        try {
          values[fname] = JSON.parse(rawStr);
        } catch {
          errBox.textContent = `${meta.label} 格式不正确，请检查数据结构`;
          errBox.style.display = "";
          return;
        }
      } else {
        values[fname] = rawStr;
      }
    }

    const sid = sessionId || state.activeSessionId;
    if (readonly) {
      clearStaleReadonlyResult(state, null, values);
      const { service, operation } = splitServiceTarget(targetName);
      await invokeServerTool(
        "call_readonly_service",
        { session_id: sid, service, operation, params: values, form_only: false },
        `正在查询「${niceLabel}」...`
      );
    } else {
      await executeWriteAction({
        sessionId: sid,
        action: targetName,
        params: values,
        niceLabel,
        directCommit: !doPreviewOnly,
      });
    }
  });

  return form;
}
