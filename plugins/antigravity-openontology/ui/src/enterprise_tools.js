/**
 * OpenOntology M0 Enterprise 3-Piece Essentials UI (Layer D · Dual-UI Frontend).
 *
 * 100% generic & ontology-agnostic:
 * 1. OSDK-validated CSV / Excel (.xlsx) Export + Two-Phase Batch Import Drawer
 * 2. AttachmentRef Form Upload Dropzone + Entity Card Clickable Preview/Download Chip
 * 3. A4 Printable Business Document / PDF Export Button
 */

import { extractToolPayload, formatActionLabel } from "./formatters.js";
import { ingestRoleDashboardMeta } from "./workbench_dashboard.js";

function _base64ToBytes(b64) {
  if (typeof atob === "function") {
    const bin = atob(b64);
    const out = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i += 1) out[i] = bin.charCodeAt(i);
    return out;
  }
  if (typeof Buffer !== "undefined") {
    return new Uint8Array(Buffer.from(b64, "base64"));
  }
  return new Uint8Array(0);
}

function _triggerBrowserDownload(doc, filename, mimeType, base64Data) {
  if (typeof Blob === "undefined" || typeof URL === "undefined" || typeof URL.createObjectURL !== "function") {
    return false;
  }
  const bytes = _base64ToBytes(base64Data);
  const blob = new Blob([bytes], { type: mimeType || "application/octet-stream" });
  const url = URL.createObjectURL(blob);
  const a = doc.createElement("a");
  a.href = url;
  a.download = filename || "download.bin";
  a.style.display = "none";
  if (doc.body && typeof doc.body.appendChild === "function") doc.body.appendChild(a);
  if (typeof a.click === "function") a.click();
  if (typeof a.remove === "function") a.remove();
  if (typeof setTimeout === "function") setTimeout(() => URL.revokeObjectURL(url), 1500);
  return true;
}

function _fileToBase64(file) {
  return new Promise((resolve, reject) => {
    if (typeof FileReader !== "undefined") {
      const reader = new FileReader();
      reader.onload = () => {
        const res = String(reader.result || "");
        const idx = res.indexOf(",");
        resolve(idx >= 0 ? res.slice(idx + 1) : res);
      };
      reader.onerror = () => reject(new Error("读取本地文件失败"));
      reader.readAsDataURL(file);
      return;
    }
    if (file && typeof file.text === "function") {
      file.text().then((t) => {
        resolve(typeof Buffer !== "undefined" ? Buffer.from(t, "utf8").toString("base64") : "");
      }, reject);
      return;
    }
    reject(new Error("当前环境不支持读取本地文件"));
  });
}

function _formatFileSize(sizeBytes) {
  const n = Number(sizeBytes || 0);
  if (!Number.isFinite(n) || n <= 0) return "";
  if (n >= 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB`;
  if (n >= 1024) return `${Math.max(1, Math.round(n / 1024))} KB`;
  return `${n} B`;
}

export function isAttachmentRefObj(val) {
  return Boolean(
    val &&
      typeof val === "object" &&
      !Array.isArray(val) &&
      typeof val.attachment_id === "string" &&
      val.attachment_id.trim() !== "" &&
      typeof val.filename === "string"
  );
}

/**
 * Render an AttachmentRef upload widget for schema_form.js (`x-oo-attachment: true`).
 */
export function createAttachmentInputWithCtx(ctx, { fname, fieldTitle, initialValue, disabled, sessionId }) {
  const { documentRef, el, bridge, setBanner } = ctx;
  const wrap = el("div", "oo-att-box");
  wrap.setAttribute("data-oo-attachment-input", fname);

  let currentRef = isAttachmentRefObj(initialValue) ? { ...initialValue } : null;

  const statusRow = el("div", "oo-att-status");
  const previewRow = el("div", "oo-att-preview");
  const pickerRow = el("div", "oo-file-picker");
  const fileInp = el("input", "oo-att-file oo-sr-file-input");
  fileInp.type = "file";
  fileInp.accept = ".png,.jpg,.jpeg,.webp,.pdf,.csv,.xlsx,.txt";
  fileInp.disabled = Boolean(disabled);
  fileInp.setAttribute("data-oo-att-file", fname);
  const pickBtn = el("button", "oo-btn oo-btn-xs", "📎 选择上传文件");
  pickBtn.type = "button";
  pickBtn.disabled = Boolean(disabled);
  pickBtn.addEventListener("click", () => {
    if (!disabled && typeof fileInp.click === "function") fileInp.click();
  });
  pickerRow.append(pickBtn, fileInp);

  const renderState = () => {
    statusRow.textContent = "";
    previewRow.textContent = "";
    if (currentRef) {
      const sz = _formatFileSize(currentRef.size_bytes);
      const badge = el(
        "span",
        "oo-badge oo-badge-ok",
        `📎 ${currentRef.filename}${sz ? ` · ${sz}` : ""}`
      );
      statusRow.appendChild(badge);
      if (!disabled) {
        const clr = el("button", "oo-btn oo-btn-xs", "移除");
        clr.type = "button";
        clr.addEventListener("click", () => {
          currentRef = null;
          fileInp.value = "";
          renderState();
        });
        statusRow.appendChild(clr);
      }
    } else {
      statusRow.appendChild(el("span", "oo-att-hint", `支持 PNG/JPG/WebP 图片、PDF 或 CSV/Excel 表格（上限 10MB）`));
    }
  };

  fileInp.addEventListener("change", async () => {
    const file = fileInp.files && fileInp.files[0];
    if (!file) return;
    if (ctx.state) ctx.state.isFormDirty = true;
    statusRow.textContent = `正在上传 ${file.name}...`;
    try {
      const b64 = await _fileToBase64(file);
      const rawRes = await bridge.callServerTool({
        name: "world_ops",
        arguments: {
          session_id: sessionId,
          op: "upload_attachment",
          filename: file.name,
          content_base64: b64,
          content_type: file.type || "",
        },
      });
      const parsed = extractToolPayload(rawRes);
      if (!parsed || parsed.ok === false || !parsed.data || !parsed.data.attachment) {
        const msg = (parsed && parsed.message) || "附件上传失败";
        statusRow.textContent = "";
        statusRow.appendChild(el("span", "oo-badge oo-badge-err", `⚠ ${msg}`));
        if (typeof setBanner === "function") setBanner(`附件上传失败：${msg}`, true);
        return;
      }
      currentRef = parsed.data.attachment;
      renderState();
      if (String(currentRef.content_type || "").startsWith("image/")) {
        const img = documentRef.createElement("img");
        img.className = "oo-att-thumb";
        img.alt = currentRef.filename;
        img.src = `data:${currentRef.content_type};base64,${b64}`;
        previewRow.appendChild(img);
      }
      if (typeof setBanner === "function") setBanner(`已上传附件：${currentRef.filename}`, false);
    } catch (err) {
      statusRow.textContent = "";
      statusRow.appendChild(el("span", "oo-badge oo-badge-err", `⚠ ${err && err.message ? err.message : "上传失败"}`));
    }
  });

  renderState();
  wrap.append(pickerRow, statusRow, previewRow);

  return {
    node: wrap,
    getValue: () => (currentRef ? { ...currentRef } : null),
    setValue: (refObj) => {
      currentRef = isAttachmentRefObj(refObj) ? { ...refObj } : null;
      renderState();
    },
  };
}

/**
 * Render an inline clickable AttachmentRef chip (with modal image/PDF preview & download).
 */
export function renderAttachmentChipWithCtx(ctx, refObj, sessionId) {
  const { documentRef, root, el, bridge, setBanner } = ctx;
  const isImg = String(refObj.content_type || "").startsWith("image/");
  const icon = isImg ? "🖼" : String(refObj.content_type || "") === "application/pdf" ? "📄" : "📎";
  const sz = _formatFileSize(refObj.size_bytes);
  const btn = el("button", "oo-btn oo-btn-xs oo-att-chip", `${icon} ${refObj.filename}${sz ? ` (${sz})` : ""}`);
  btn.type = "button";
  btn.setAttribute("data-oo-attachment-id", refObj.attachment_id);
  btn.title = `点击预览或下载附件：${refObj.filename}`;
  btn.addEventListener("click", async (ev) => {
    if (ev && typeof ev.stopPropagation === "function") ev.stopPropagation();
    try {
      const rawRes = await bridge.callServerTool({
        name: "world_ops",
        arguments: {
          session_id: sessionId,
          op: "get_attachment",
          attachment_id: refObj.attachment_id,
        },
      });
      const parsed = extractToolPayload(rawRes);
      if (!parsed || parsed.ok === false || !parsed.data) {
        if (typeof setBanner === "function") setBanner((parsed && parsed.message) || "无法读取附件", true);
        return;
      }
      const d = parsed.data;
      const mime = String(d.content_type || "application/octet-stream");
      if (mime.startsWith("image/")) {
        const modal = el("div", "oo-att-modal");
        modal.setAttribute("data-oo-att-preview-modal", refObj.attachment_id);
        const box = el("div", "oo-att-modal-box");
        const head = el("div", "oo-item-top");
        head.appendChild(el("strong", "", d.filename || refObj.filename));
        const dlBtn = el("button", "oo-btn oo-btn-xs oo-btn-primary", "⬇ 下载原图");
        dlBtn.type = "button";
        dlBtn.addEventListener("click", () => _triggerBrowserDownload(documentRef, d.filename, mime, d.content_base64));
        const closeBtn = el("button", "oo-btn oo-btn-xs", "关闭");
        closeBtn.type = "button";
        closeBtn.addEventListener("click", () => modal.remove());
        head.append(dlBtn, closeBtn);
        const img = documentRef.createElement("img");
        img.className = "oo-att-modal-img";
        img.alt = d.filename || refObj.filename;
        img.src = `data:${mime};base64,${d.content_base64}`;
        box.append(head, img);
        modal.appendChild(box);
        root.appendChild(modal);
      } else {
        _triggerBrowserDownload(documentRef, d.filename || refObj.filename, mime, d.content_base64);
        if (typeof setBanner === "function") setBanner(`已下载附件：${d.filename || refObj.filename}`, false);
      }
    } catch (err) {
      if (typeof setBanner === "function") setBanner(`读取附件失败：${err && err.message ? err.message : err}`, true);
    }
  });
  return btn;
}

/**
 * Mount CSV/Excel Export + Two-Phase Batch Import toolbar on any non-public Entity Table card.
 */
export function mountTableExportImportBar(ctx, hostEl, card, { requeryTable }) {
  const { documentRef, el, bridge, setBanner } = ctx;
  const p = card.payload || {};
  const isPublic = Boolean(card.actor && card.actor.role === "__public__");
  const entityName = p.entity_type || p.entity;
  if (isPublic || !entityName) return;

  const sid = card.session_id || ctx.state.activeSessionId;
  const bar = el("div", "oo-enterprise-bar");
  bar.setAttribute("data-oo-enterprise-table-bar", entityName);

  const runExport = async (fmt) => {
    try {
      const rawRes = await bridge.callServerTool({
        name: "world_ops",
        arguments: {
          session_id: sid,
          op: "export_tabular",
          entity: entityName,
          format: fmt,
          where: p.applied_filters && typeof p.applied_filters === "object" ? p.applied_filters : undefined,
        },
      });
      const parsed = extractToolPayload(rawRes);
      if (!parsed || parsed.ok === false || !parsed.data) {
        if (typeof setBanner === "function") setBanner((parsed && parsed.message) || "导出失败", true);
        return;
      }
      const d = parsed.data;
      _triggerBrowserDownload(documentRef, d.filename, d.mime_type, d.content_base64);
      if (typeof setBanner === "function") {
        setBanner(`已导出 ${d.row_count} 条记录（${d.filename}，已按权限自动脱敏）`, false);
      }
    } catch (err) {
      if (typeof setBanner === "function") setBanner(`导出失败：${err && err.message ? err.message : err}`, true);
    }
  };

  const csvBtn = el("button", "oo-btn oo-btn-xs", "⬇ 导出 CSV");
  csvBtn.type = "button";
  csvBtn.setAttribute("data-oo-export-csv", entityName);
  csvBtn.addEventListener("click", () => runExport("csv"));

  const xlsxBtn = el("button", "oo-btn oo-btn-xs", "⬇ 导出 Excel");
  xlsxBtn.type = "button";
  xlsxBtn.setAttribute("data-oo-export-xlsx", entityName);
  xlsxBtn.addEventListener("click", () => runExport("xlsx"));

  bar.append(csvBtn, xlsxBtn);

  const createOps = Array.isArray(p.create_actions)
    ? p.create_actions
        .map((a) => (a ? { ...a, _opName: a.action || a.name || "" } : null))
        .filter((a) => a && a._opName)
    : [];
  let importDrawer = null;
  if (createOps.length > 0) {
    const impBtn = el("button", "oo-btn oo-btn-xs", "⬆ 批量导入");
    impBtn.type = "button";
    impBtn.setAttribute("data-oo-import-open", entityName);
    importDrawer = el("div", "oo-import-drawer");
    importDrawer.style.display = "none";
    importDrawer.setAttribute("data-oo-import-drawer", entityName);

    let selectedB64 = "";
    let selectedName = "";
    let lastPreviewOk = false;

    const head = el("div", "oo-item-top");
    head.appendChild(el("strong", "", `批量导入（支持 CSV / Excel .xlsx，全量走业务红线校验）`));
    const closeImp = el("button", "oo-btn oo-btn-xs", "收起");
    closeImp.type = "button";
    closeImp.addEventListener("click", () => {
      importDrawer.style.display = "none";
    });
    head.appendChild(closeImp);

    const ctrlRow = el("div", "oo-actions");
    const actSel = el("select", "oo-input");
    for (const op of createOps) {
      const o = el("option", "", op.label || formatActionLabel(op._opName, op.description));
      o.value = op._opName;
      actSel.appendChild(o);
    }
    if (createOps.length > 0) actSel.value = createOps[0]._opName;
    const filePickerWrap = el("span", "oo-file-picker");
    const fileInp = el("input", "oo-input oo-sr-file-input");
    fileInp.type = "file";
    fileInp.accept = ".csv,.xlsx";
    fileInp.setAttribute("data-oo-import-file", entityName);
    const pickFileBtn = el("button", "oo-btn oo-btn-xs", "📂 选择表格文件");
    pickFileBtn.type = "button";
    pickFileBtn.addEventListener("click", () => {
      if (typeof fileInp.click === "function") fileInp.click();
    });
    const pickedNameSpan = el("span", "oo-att-hint", "未选择文件");
    filePickerWrap.append(pickFileBtn, pickedNameSpan, fileInp);

    const tplBtn = el("button", "oo-btn oo-btn-xs", "📄 下载导入模板");
    tplBtn.type = "button";
    tplBtn.setAttribute("data-oo-import-template", entityName);
    tplBtn.addEventListener("click", async () => {
      try {
        const rawRes = await bridge.callServerTool({
          name: "world_ops",
          arguments: {
            session_id: sid,
            op: "import_template",
            action: actSel.value,
          },
        });
        const parsed = extractToolPayload(rawRes);
        if (!parsed || parsed.ok === false || !parsed.data || !parsed.data.content_base64) {
          resultBox.textContent = "";
          resultBox.appendChild(el("div", "oo-item oo-item-err", (parsed && parsed.message) || "下载导入模板失败"));
          return;
        }
        const d = parsed.data;
        _triggerBrowserDownload(documentRef, d.filename, d.mime_type, d.content_base64);
        const cols = Array.isArray(d.columns) ? d.columns : [];
        const reqCols = cols.filter((c) => c && c.required).map((c) => c.label);
        const autoCols = cols.filter((c) => c && c.auto_generated).map((c) => c.label);
        const tipParts = [`已下载标准导入模板：${d.filename}`];
        if (reqCols.length > 0) tipParts.push(`必填列：${reqCols.join("、")}`);
        if (autoCols.length > 0) tipParts.push(`自动编号列（留空自动顺延）：${autoCols.join("、")}`);
        resultBox.textContent = "";
        resultBox.appendChild(el("div", "oo-kv", tipParts.join("；")));
      } catch (err) {
        resultBox.textContent = "";
        resultBox.appendChild(el("div", "oo-item oo-item-err", `下载导入模板失败：${err && err.message ? err.message : err}`));
      }
    });

    const previewBtn = el("button", "oo-btn oo-btn-primary oo-btn-xs", "1. 预演校验");
    previewBtn.type = "button";
    previewBtn.setAttribute("data-oo-import-preview", entityName);

    const commitBtn = el("button", "oo-btn oo-btn-xs", "2. 确认原子导入");
    commitBtn.type = "button";
    commitBtn.disabled = true;
    commitBtn.setAttribute("data-oo-import-commit", entityName);

    const resultBox = el("div", "oo-import-result");
    const tipLine = el(
      "div",
      "oo-att-hint",
      "提示：支持直接上传本页导出的中文表头表格或下载标准模板；自动发号列留空即可顺延编号，校验未通过时整批回滚零脏账。"
    );

    fileInp.addEventListener("change", async () => {
      const f = fileInp.files && fileInp.files[0];
      lastPreviewOk = false;
      commitBtn.disabled = true;
      resultBox.textContent = "";
      if (!f) {
        selectedB64 = "";
        selectedName = "";
        pickedNameSpan.textContent = "未选择文件";
        return;
      }
      selectedName = f.name;
      pickedNameSpan.textContent = f.name;
      selectedB64 = await _fileToBase64(f);
      resultBox.appendChild(el("div", "oo-kv", `已选择文件：${f.name}，请点击「1. 预演校验」。`));
    });

    const runImport = async (isDryRun) => {
      if (!selectedB64) {
        resultBox.textContent = "";
        resultBox.appendChild(el("div", "oo-item oo-item-err", "请先选择要导入的 CSV 或 Excel (.xlsx) 文件"));
        return;
      }
      const rawRes = await bridge.callServerTool({
        name: "world_ops",
        arguments: {
          session_id: sid,
          op: "import_tabular",
          action: actSel.value,
          filename: selectedName || "import.csv",
          content_base64: selectedB64,
          dry_run: isDryRun,
          atomic: true,
        },
      });
      const parsed = extractToolPayload(rawRes);
      resultBox.textContent = "";
      if (!parsed || parsed.ok === false || !parsed.data) {
        resultBox.appendChild(el("div", "oo-item oo-item-err", (parsed && parsed.message) || "批量导入执行失败"));
        return;
      }
      const rep = parsed.data;
      const summaryCls = rep.failed > 0 ? "oo-status-banner oo-status-err" : "oo-status-banner";
      const verb = isDryRun ? "预演完成" : rep.committed ? "导入成功" : "已全部回滚";
      resultBox.appendChild(
        el("div", summaryCls, `${verb}：共 ${rep.total} 行 · 通过 ${rep.succeeded} 行 · 失败 ${rep.failed} 行`)
      );
      const rowsList = Array.isArray(rep.rows) ? rep.rows.slice(0, 20) : [];
      for (const rr of rowsList) {
        const line = el("div", rr.ok ? "oo-kv" : "oo-item oo-item-err");
        line.textContent = rr.ok
          ? `✅ 第 ${rr.row_num} 行：校验通过`
          : `❌ 第 ${rr.row_num} 行：${rr.error_message || rr.error_code || "校验失败"}`;
        resultBox.appendChild(line);
      }
      if (isDryRun) {
        lastPreviewOk = rep.total > 0 && rep.failed === 0;
        commitBtn.disabled = !lastPreviewOk;
        if (lastPreviewOk) commitBtn.className = "oo-btn oo-btn-primary oo-btn-xs";
      } else if (rep.committed) {
        commitBtn.disabled = true;
        if (ctx.state) ingestRoleDashboardMeta(ctx.state, parsed);
        if (typeof setBanner === "function") setBanner(`批量导入完成：成功写入 ${rep.succeeded} 条记录`, false);
        if (typeof requeryTable === "function") requeryTable({ offset: 0 });
      }
    };

    previewBtn.addEventListener("click", () => runImport(true));
    commitBtn.addEventListener("click", () => runImport(false));
    if (createOps.length > 1) ctrlRow.appendChild(actSel);
    ctrlRow.append(tplBtn, filePickerWrap, previewBtn, commitBtn);
    importDrawer.append(head, tipLine, ctrlRow, resultBox);

    impBtn.addEventListener("click", () => {
      importDrawer.style.display = importDrawer.style.display === "none" ? "" : "none";
    });
    bar.appendChild(impBtn);
  }

  hostEl.appendChild(bar);
  if (importDrawer) hostEl.appendChild(importDrawer);
}

/**
 * Mount a clean A4 Print / Save-as-PDF button on any non-public Entity Detail card.
 */
export function mountEntityPrintButton(ctx, hostEl, card) {
  const { documentRef, root, el, bridge, setBanner } = ctx;
  const p = card.payload || {};
  const isPublic = Boolean(card.actor && card.actor.role === "__public__");
  if (isPublic || p.view !== "detail" || !p.entity_type || p.primary_key === undefined || p.primary_key === null) {
    return;
  }
  const sid = card.session_id || ctx.state.activeSessionId;
  const bar = el("div", "oo-enterprise-bar oo-enterprise-bar-detail");
  const printBtn = el("button", "oo-btn oo-btn-xs", "🖨 打印 / 导出 PDF");
  printBtn.type = "button";
  printBtn.setAttribute("data-oo-print-doc", `${p.entity_type}:${p.primary_key}`);
  printBtn.addEventListener("click", async () => {
    try {
      const rawRes = await bridge.callServerTool({
        name: "world_ops",
        arguments: {
          session_id: sid,
          op: "render_print_doc",
          entity: p.entity_type,
          pk: p.primary_key,
        },
      });
      const parsed = extractToolPayload(rawRes);
      if (!parsed || parsed.ok === false || !parsed.data || !parsed.data.html) {
        if (typeof setBanner === "function") setBanner((parsed && parsed.message) || "生成打印单据失败", true);
        return;
      }
      const htmlStr = String(parsed.data.html);
      if (typeof setBanner === "function") setBanner(`已生成可打印单据：${parsed.data.title || p.primary_key}`, false);
      const modal = el("div", "oo-att-modal");
      modal.setAttribute("data-oo-print-modal", String(p.primary_key));
      const box = el("div", "oo-att-modal-box");
      const head = el("div", "oo-item-top");
      head.appendChild(el("strong", "", `打印单据预览 · ${parsed.data.title || p.primary_key}`));
      const iframe = documentRef.createElement("iframe");
      iframe.className = "oo-print-iframe";
      iframe.setAttribute("srcdoc", htmlStr);
      const actGroup = el("div", "oo-actions oo-actions-inline");
      const doPrintBtn = el("button", "oo-btn oo-btn-xs oo-btn-primary", "🖨 立即打印 / 另存 PDF");
      doPrintBtn.type = "button";
      doPrintBtn.addEventListener("click", () => {
        try {
          if (iframe.contentWindow && typeof iframe.contentWindow.print === "function") {
            iframe.contentWindow.focus();
            iframe.contentWindow.print();
          }
        } catch {
          if (typeof setBanner === "function") setBanner("请点击右侧下载打印页后用浏览器打印", false);
        }
      });
      const dlBtn = el("button", "oo-btn oo-btn-xs", "⬇ 下载打印页");
      dlBtn.type = "button";
      dlBtn.addEventListener("click", () => {
        const b64 =
          typeof btoa === "function"
            ? btoa(unescape(encodeURIComponent(htmlStr)))
            : typeof Buffer !== "undefined"
              ? Buffer.from(htmlStr, "utf8").toString("base64")
              : "";
        _triggerBrowserDownload(documentRef, `${p.entity_type}_${p.primary_key}.html`, "text/html; charset=utf-8", b64);
      });
      const closeBtn = el("button", "oo-btn oo-btn-xs", "关闭");
      closeBtn.type = "button";
      closeBtn.addEventListener("click", () => modal.remove());
      actGroup.append(doPrintBtn, dlBtn, closeBtn);
      head.append(actGroup);
      box.append(head, iframe);
      modal.appendChild(box);
      root.appendChild(modal);
    } catch (err) {
      if (typeof setBanner === "function") setBanner(`打印预览失败：${err && err.message ? err.message : err}`, true);
    }
  });
  bar.appendChild(printBtn);
  hostEl.appendChild(bar);
}
