window.__ModuleLoader__.load({
  id: "dsh-openontology-m0",
  factory: () => {
    var module = { exports: {} };
    var exports = module.exports;

    const VERSION = "0.1.0";
    const WRAP_CLASS = "dsh-oo-card-wrap";
    const CARD_SCHEMA = "oo.card/v1";
    const processed = new Map();
    let styleEl = null;

    function ensureStyles() {
      if (styleEl && styleEl.isConnected) return;
      const style = document.createElement("style");
      style.setAttribute("data-plugin", "dsh-openontology-m0");
      style.textContent = [
        `.${WRAP_CLASS}{margin:10px 0;scroll-margin-bottom:120px;border:1px solid rgba(128,128,128,.32);border-radius:10px;overflow:hidden;background:rgba(128,128,128,.04);font-size:13px;line-height:1.5}`,
        `.${WRAP_CLASS}.oo-sandbox{border-color:rgba(245,158,11,.65)}`,
        `.oo-head{display:flex;align-items:center;gap:8px;flex-wrap:wrap;padding:7px 12px;border-bottom:1px solid rgba(128,128,128,.22);background:rgba(128,128,128,.06)}`,
        `.oo-title{font-weight:700;font-size:13px;margin-right:auto}`,
        `.oo-badge{display:inline-flex;align-items:center;padding:1px 7px;border-radius:999px;font-size:11px;font-weight:600;border:1px solid rgba(128,128,128,.35)}`,
        `.oo-badge-role{background:rgba(99,102,241,.16);border-color:rgba(99,102,241,.45)}`,
        `.oo-badge-entity{background:rgba(14,165,233,.16);border-color:rgba(14,165,233,.45)}`,
        `.oo-badge-service{background:rgba(16,185,129,.16);border-color:rgba(16,185,129,.45)}`,
        `.oo-badge-sandbox{background:rgba(245,158,11,.22);border-color:rgba(245,158,11,.6);color:#d97706}`,
        `.oo-badge-live{background:rgba(34,197,94,.16);border-color:rgba(34,197,94,.45)}`,
        `.oo-badge-warn{background:rgba(245,158,11,.18);border-color:rgba(245,158,11,.55)}`,
        `.oo-badge-err{background:rgba(239,68,68,.18);border-color:rgba(239,68,68,.55);color:#ef4444}`,
        `.oo-badge-mask{background:rgba(148,163,184,.18);font-family:monospace}`,
        `.oo-subbar{display:flex;align-items:center;gap:8px;flex-wrap:wrap;padding:5px 12px;font-size:11px;opacity:.82;border-bottom:1px solid rgba(128,128,128,.16)}`,
        `.oo-body{padding:10px 12px;overflow:auto;max-height:72vh}`,
        `.oo-sec-title{font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:.04em;opacity:.72;margin:10px 0 6px}`,
        `.oo-sec-title:first-child{margin-top:0}`,
        `.oo-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(190px,1fr));gap:8px}`,
        `.oo-kv{padding:6px 8px;border:1px solid rgba(128,128,128,.2);border-radius:7px;background:rgba(128,128,128,.03)}`,
        `.oo-kv-k{font-size:11px;opacity:.7;display:flex;align-items:center;gap:4px}`,
        `.oo-kv-v{font-size:13px;font-weight:600;word-break:break-word;margin-top:2px}`,
        `.oo-fsm{display:flex;align-items:center;gap:6px;flex-wrap:wrap;padding:6px 0}`,
        `.oo-fsm-st{padding:3px 9px;border-radius:999px;font-size:11px;border:1px solid rgba(128,128,128,.35);opacity:.65}`,
        `.oo-fsm-cur{background:rgba(59,130,246,.22);border-color:rgba(59,130,246,.7);font-weight:700;opacity:1}`,
        `.oo-fsm-next{background:rgba(34,197,94,.16);border-color:rgba(34,197,94,.6);opacity:1}`,
        `.oo-table-wrap{width:100%;overflow-x:auto;border:1px solid rgba(128,128,128,.2);border-radius:7px}`,
        `.oo-table{width:100%;border-collapse:collapse;font-size:12px}`,
        `.oo-table th,.oo-table td{text-align:left;padding:6px 8px;border-bottom:1px solid rgba(128,128,128,.2);vertical-align:top}`,
        `.oo-table th{font-weight:700;opacity:.85;background:rgba(128,128,128,.06);white-space:nowrap}`,
        `.oo-table td{white-space:nowrap;max-width:340px;overflow:hidden;text-overflow:ellipsis}`,
        `.oo-table td.oo-cell-wrap{white-space:normal;word-break:break-word;min-width:180px;max-width:340px}`,
        `.oo-table tr:last-child td{border-bottom:none}`,
        `.oo-diff-del{color:#ef4444;text-decoration:line-through}`,
        `.oo-diff-arrow{opacity:.65;margin:0 5px;font-weight:600}`,
        `.oo-diff-add{color:#16a34a;font-weight:700}`,
        `.oo-item{padding:8px 10px;border:1px solid rgba(128,128,128,.22);border-radius:8px;margin-bottom:6px;background:rgba(128,128,128,.03)}`,
        `.oo-item-top{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-bottom:4px}`,
        `.oo-actions{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-top:8px}`,
        `.oo-btn{border:1px solid rgba(128,128,128,.4);background:transparent;color:inherit;border-radius:6px;padding:3px 10px;font-size:11px;cursor:pointer;font-family:inherit;line-height:1.5}`,
        `.oo-btn:hover{border-color:rgba(128,128,128,.8);background:rgba(128,128,128,.08)}`,
        `.oo-btn-primary{background:rgba(59,130,246,.22);border-color:rgba(59,130,246,.65);font-weight:600}`,
        `.oo-btn-danger{background:rgba(239,68,68,.18);border-color:rgba(239,68,68,.55);color:#ef4444;font-weight:600}`,
        `.oo-btn-on{background:rgba(37,99,235,.22);border-color:rgba(37,99,235,.85);font-weight:700}`,
        `.oo-form{margin-top:8px;padding:10px;border:1px solid rgba(59,130,246,.38);border-radius:8px;background:rgba(59,130,246,.04)}`,
        `.oo-form-head{display:flex;align-items:center;gap:6px;margin-bottom:8px;font-weight:600;font-size:12px}`,
        `.oo-form-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:8px}`,
        `.oo-field{display:flex;flex-direction:column;gap:3px}`,
        `.oo-field label{font-size:11px;font-weight:600;opacity:.82}`,
        `.oo-req{color:#ef4444;margin-left:2px}`,
        `.oo-input{padding:5px 8px;border:1px solid rgba(128,128,128,.45);border-radius:6px;background:transparent;color:inherit;font-size:12px;font-family:inherit}`,
        `.oo-input[readonly]{opacity:.72;background:rgba(128,128,128,.12);cursor:not-allowed}`,
        `.oo-input:focus{outline:none;border-color:rgba(59,130,246,.85)}`,
        `.oo-form-err{color:#ef4444;font-size:11px;margin-top:6px}`,
        `.oo-json{margin:0;padding:8px;font-size:11px;overflow:auto;max-height:52vh;white-space:pre-wrap;word-break:break-word;font-family:ui-monospace,SFMono-Regular,Menlo,monospace}`
      ].join("");
      document.head.appendChild(style);
      styleEl = style;
    }

    function el(tag, className, text) {
      const node = document.createElement(tag);
      if (className) node.className = className;
      if (text !== undefined && text !== null) node.textContent = String(text);
      return node;
    }

    function formatValue(val) {
      if (val === null || val === undefined) return "—";
      if (val === "") return "(空)";
      if (typeof val === "object") {
        try { return JSON.stringify(val); } catch { return String(val); }
      }
      return String(val);
    }

    function flashButton(btn, text) {
      if (!btn) return;
      const prev = btn.textContent;
      btn.textContent = text;
      setTimeout(() => { btn.textContent = prev; }, 1600);
    }

    function fillTextareaComposer(input, promptText) {
      const setter = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, "value")?.set;
      if (setter) setter.call(input, promptText);
      else input.value = promptText;
      input.dispatchEvent(new Event("input", { bubbles: true }));
      input.focus();
      return true;
    }

    function readComposerText(input) {
      const text = typeof input.innerText === "string" && input.innerText !== ""
        ? input.innerText
        : (typeof input.textContent === "string" ? input.textContent : "");
      return text.trim();
    }

    function pressComposerKey(input, init) {
      try {
        const ev = new KeyboardEvent("keydown", { bubbles: true, cancelable: true, ...init });
        input.dispatchEvent(ev);
        return ev.defaultPrevented;
      } catch (_) {
        return false;
      }
    }

    // Clear through Lexical's own keymap (select-all + Backspace) so a repeated
    // card submit replaces the previous instruction instead of appending to it.
    function clearRichComposer(input) {
      const nav = typeof navigator !== "undefined" ? navigator : {};
      const isMac = /Mac|iPhone|iPad|iPod/i.test(String(nav.platform || nav.userAgent || ""));
      pressComposerKey(input, { key: "a", code: "KeyA", metaKey: isMac, ctrlKey: !isMac });
      pressComposerKey(input, { key: "Backspace", code: "Backspace" });
    }

    // DSH Web's composer is a shell-owned Lexical editor bound to a
    // contenteditable div (`data-composer-input`), not a <textarea>; assigning
    // `.value` does nothing there. Insert the text through the editor's own
    // paste pipeline (synthetic ClipboardEvent carrying text/plain) so the
    // draft becomes a normal, editable composer entry the human can send.
    function fillRichComposer(input, promptText) {
      const doc = input.ownerDocument || document;
      try { input.focus({ preventScroll: true }); } catch (_) { try { input.focus(); } catch (_) {} }
      const wanted = String(promptText).trim();
      const current = readComposerText(input);
      if (current === wanted) return true; // already filled: never append a duplicate
      if (current !== "") clearRichComposer(input);
      try {
        if (typeof DataTransfer === "function" && typeof ClipboardEvent === "function") {
          const dt = new DataTransfer();
          dt.setData("text/plain", promptText);
          const paste = new ClipboardEvent("paste", { bubbles: true, cancelable: true, clipboardData: dt });
          input.dispatchEvent(paste);
          if (paste.defaultPrevented) return true;
        }
      } catch (_) {}
      // Legacy fallback for hosts that cannot construct a ClipboardEvent.
      try {
        if (typeof doc.execCommand === "function") {
          return doc.execCommand("insertText", false, promptText) === true;
        }
      } catch (_) {}
      return false;
    }

    const AUTO_SUBMIT_WINDOW_MS = 1500;
    let lastAutoSubmit = { text: "", at: 0 };

    // Send the freshly filled draft through the composer's own Enter keymap, so
    // a card button ("执行查询" / "沙盘预演" / "确认提交执行") truly submits the
    // instruction instead of leaving it parked in the input box.
    function scheduleAutoSubmit(input, promptText) {
      const wanted = String(promptText).trim();
      setTimeout(() => {
        try {
          if (readComposerText(input) !== wanted) return;
          lastAutoSubmit = { text: promptText, at: Date.now() };
          pressComposerKey(input, { key: "Enter", code: "Enter" });
        } catch (_) {}
      }, 0);
    }

    function writePromptToComposer(promptText, btn, options) {
      const autoSubmit = !(options && options.autoSubmit === false);
      // Prefer DSH's rich composer, then a plain textarea, then any contenteditable.
      const composer =
        document.querySelector("[data-composer-input]") ||
        document.querySelector("textarea") ||
        document.querySelector("[contenteditable='true']");
      const rich = !!composer && composer.tagName !== "TEXTAREA";
      if (rich && autoSubmit) {
        const now = Date.now();
        if (lastAutoSubmit.text === promptText && now - lastAutoSubmit.at < AUTO_SUBMIT_WINDOW_MS) {
          flashButton(btn, "已发送 ✓");
          return true; // the same instruction was just sent; do not submit twice
        }
      }
      let filled = false;
      if (composer && composer.tagName === "TEXTAREA") {
        filled = fillTextareaComposer(composer, promptText);
      } else if (composer) {
        filled = fillRichComposer(composer, promptText);
      }
      if (filled) {
        if (rich && autoSubmit) {
          flashButton(btn, "已发送 ✓");
          scheduleAutoSubmit(composer, promptText);
        } else {
          flashButton(btn, autoSubmit ? "已填入输入框 ✓" : "已填入，请补充后发送");
        }
        return true;
      }
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(promptText).then(() => {
          flashButton(btn, "已复制指令 ✓");
        }).catch(() => {});
        return true;
      }
      return false;
    }

    function dispatchInteraction(intent, btn) {
      if (!intent.execution && String(intent.id || "").startsWith("cancel_")) {
        btn.textContent = "已取消预览";
        btn.disabled = true;
        return;
      }
      const promptText = intent.fallback_prompt || (
        intent.execution
          ? `请执行 ${intent.execution.tool}(${JSON.stringify(intent.execution.params || {})})`
          : intent.label
      );
      // High-risk / fill-in-reason intents (requires_confirm: true, e.g. reject/complete)
      // must stop in the composer so the human can type a reason and confirm manually.
      const shouldAutoSubmit = intent.requires_confirm !== true;
      writePromptToComposer(promptText, btn, { autoSubmit: shouldAutoSubmit });
    }

    function resolvePropType(propSchema) {
      if (!propSchema || typeof propSchema !== "object") return "string";
      if (Array.isArray(propSchema.enum) && propSchema.enum.length > 0) return "enum";
      if (propSchema.type) return String(propSchema.type);
      if (Array.isArray(propSchema.anyOf)) {
        const nonNull = propSchema.anyOf.find((s) => s && s.type && s.type !== "null");
        if (nonNull) return String(nonNull.type);
      }
      return "string";
    }

    function inferSchemaFromParams(params) {
      const props = {};
      const req = [];
      if (!params || typeof params !== "object") return { type: "object", properties: props, required: req };
      for (const [k, v] of Object.entries(params)) {
        let tp = "string";
        if (typeof v === "boolean") tp = "boolean";
        else if (typeof v === "number") tp = Number.isInteger(v) ? "integer" : "number";
        else if (v && typeof v === "object") tp = Array.isArray(v) ? "array" : "object";
        props[k] = { type: tp, title: k };
        req.push(k);
      }
      return { type: "object", properties: props, required: req };
    }

    function buildSchemaForm({ targetName, readonly, inputSchema, initialParams, lockedFields, description, onClose }) {
      const schema = (inputSchema && inputSchema.properties && Object.keys(inputSchema.properties).length > 0)
        ? inputSchema
        : inferSchemaFromParams(initialParams);
      const props = schema.properties || {};
      const requiredSet = new Set(Array.isArray(schema.required) ? schema.required : []);
      const locked = lockedFields && typeof lockedFields === "object" ? lockedFields : {};
      const init = { ...(initialParams && typeof initialParams === "object" ? initialParams : {}), ...locked };

      const form = el("form", "oo-form");
      form.setAttribute("data-oo-form-target", targetName);

      const head = el("div", "oo-form-head");
      head.appendChild(el("span", "", `${readonly ? "🔍 参数表单" : "⚡ 受控参数表单"} · ${targetName}`));
      if (description && description !== targetName) {
        head.appendChild(el("span", "oo-badge", description));
      }
      form.appendChild(head);

      const grid = el("div", "oo-form-grid");
      const controls = new Map();

      for (const [fname, fschema] of Object.entries(props)) {
        const isLocked = fname in locked && locked[fname] !== undefined && locked[fname] !== null;
        const fieldBox = el("div", "oo-field");
        const lbl = document.createElement("label");
        lbl.textContent = fname;
        if (requiredSet.has(fname)) {
          lbl.appendChild(el("span", "oo-req", "*"));
        }
        if (isLocked) {
          lbl.appendChild(el("span", "oo-badge oo-badge-mask", "🔒 已锁定"));
        }
        fieldBox.appendChild(lbl);

        const ftype = resolvePropType(fschema);
        const rawInit = fname in init ? init[fname] : fschema.default;
        let ctrl;
        if (ftype === "enum") {
          ctrl = el("select", "oo-input");
          for (const optVal of fschema.enum) {
            const opt = el("option", "", String(optVal));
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
        } else if (ftype === "integer" || ftype === "number") {
          ctrl = el("input", "oo-input");
          ctrl.type = "number";
          ctrl.step = ftype === "integer" ? "1" : "any";
          if (rawInit !== undefined && rawInit !== null) ctrl.value = String(rawInit);
          if (isLocked) { ctrl.readOnly = true; ctrl.setAttribute("readonly", "readonly"); }
        } else {
          ctrl = el("input", "oo-input");
          ctrl.type = "text";
          if (rawInit !== undefined && rawInit !== null) {
            ctrl.value = typeof rawInit === "object" ? JSON.stringify(rawInit) : String(rawInit);
          }
          if (isLocked) { ctrl.readOnly = true; ctrl.setAttribute("readonly", "readonly"); }
        }
        ctrl.name = fname;
        ctrl.setAttribute("data-oo-field", fname);
        if (fschema.description && ctrl.tagName === "INPUT" && ctrl.type !== "checkbox") {
          ctrl.placeholder = String(fschema.description);
        }
        controls.set(fname, { ctrl, ftype, required: requiredSet.has(fname) });
        fieldBox.appendChild(ctrl);
        grid.appendChild(fieldBox);
      }
      form.appendChild(grid);

      const errBox = el("div", "oo-form-err", "");
      errBox.style.display = "none";
      form.appendChild(errBox);

      const bar = el("div", "oo-actions");
      const submitBtn = el("button", "oo-btn oo-btn-primary", readonly ? "执行查询" : "沙盘预演 (dry_run)");
      submitBtn.type = "submit";
      bar.appendChild(submitBtn);
      if (typeof onClose === "function") {
        const closeBtn = el("button", "oo-btn", "收起");
        closeBtn.type = "button";
        closeBtn.addEventListener("click", () => onClose());
        bar.appendChild(closeBtn);
      }
      form.appendChild(bar);

      form.addEventListener("submit", (ev) => {
        if (ev && typeof ev.preventDefault === "function") ev.preventDefault();
        errBox.style.display = "none";
        errBox.textContent = "";
        const values = {};
        for (const [fname, meta] of controls.entries()) {
          if (meta.ftype === "boolean") {
            values[fname] = Boolean(meta.ctrl.checked);
            continue;
          }
          const rawStr = String(meta.ctrl.value ?? "").trim();
          if (rawStr === "") {
            if (meta.required) {
              errBox.textContent = `请填写必填参数：${fname}`;
              errBox.style.display = "";
              return;
            }
            continue;
          }
          if (meta.ftype === "integer") {
            const parsed = parseInt(rawStr, 10);
            if (Number.isNaN(parsed)) {
              errBox.textContent = `参数 ${fname} 必须为整数`;
              errBox.style.display = "";
              return;
            }
            values[fname] = parsed;
          } else if (meta.ftype === "number") {
            const parsed = parseFloat(rawStr);
            if (Number.isNaN(parsed)) {
              errBox.textContent = `参数 ${fname} 必须为数字`;
              errBox.style.display = "";
              return;
            }
            values[fname] = parsed;
          } else if (meta.ftype === "object" || meta.ftype === "array") {
            try {
              values[fname] = JSON.parse(rawStr);
            } catch {
              errBox.textContent = `参数 ${fname} 必须为合法 JSON`;
              errBox.style.display = "";
              return;
            }
          } else {
            values[fname] = rawStr;
          }
        }
        const promptText = readonly
          ? `请调用只读服务 ${targetName}，参数：${JSON.stringify(values)}`
          : `请先用 dry_run_action 预演 ${targetName}，参数：${JSON.stringify(values)}`;
        writePromptToComposer(promptText, submitBtn);
      });

      return form;
    }

    function renderActionButton(intent) {
      const cls = intent.style === "primary"
        ? "oo-btn oo-btn-primary"
        : intent.style === "danger"
          ? "oo-btn oo-btn-danger"
          : "oo-btn";
      const btn = el("button", cls, intent.label || intent.id || "执行");
      btn.type = "button";
      btn.addEventListener("click", () => dispatchInteraction(intent, btn));
      return btn;
    }

    function renderRolePayload(body, card) {
      const p = card.payload || {};
      const role = p.role || {};
      const inbox = p.inbox || {};
      const shortcuts = p.shortcuts || {};

      if (role.description) {
        body.appendChild(el("div", "", role.description));
      }

      // 1. WorkItem Inbox
      const ibTitle = el(
        "div",
        "oo-sec-title",
        `待办 WorkItem 收件箱（OPEN ${inbox.open_count ?? 0} · IN_PROGRESS ${inbox.in_progress_count ?? 0}）`
      );
      body.appendChild(ibTitle);
      const items = Array.isArray(inbox.items) ? inbox.items : [];
      if (items.length === 0) {
        body.appendChild(el("div", "oo-kv", "当前无待办或处理中任务"));
      } else {
        for (const wi of items) {
          const box = el("div", "oo-item");
          const top = el("div", "oo-item-top");
          top.appendChild(el("span", "oo-badge oo-badge-role", wi.item_id || "WorkItem"));
          const stCls = wi.status === "IN_PROGRESS" ? "oo-badge oo-badge-warn" : "oo-badge";
          top.appendChild(el("span", stCls, wi.status || "OPEN"));
          if (wi.from_role) top.appendChild(el("span", "", `来自 ${wi.from_role}`));
          if (wi.operation) top.appendChild(el("span", "oo-badge", wi.operation));
          box.appendChild(top);
          if (wi.summary) box.appendChild(el("div", "", wi.summary));
          if (Array.isArray(wi.actions) && wi.actions.length > 0) {
            const bar = el("div", "oo-actions");
            for (const act of wi.actions) bar.appendChild(renderActionButton(act));
            box.appendChild(bar);
          }
          body.appendChild(box);
        }
      }

      // 2. SOPs
      const sops = Array.isArray(role.sops) ? role.sops : [];
      if (sops.length > 0) {
        body.appendChild(el("div", "oo-sec-title", `岗位 SOP（${sops.length}）`));
        for (const s of sops) {
          const box = el("div", "oo-item");
          const top = el("div", "oo-item-top");
          top.appendChild(el("strong", "", s.name || "sop"));
          if (s.trigger) top.appendChild(el("span", "oo-badge", `触发：${s.trigger}`));
          box.appendChild(top);
          if (s.instructions) box.appendChild(el("div", "", s.instructions));
          body.appendChild(box);
        }
      }

      // 3. Shortcuts (write_ops + readonly_ops + inline editable parameter form)
      const wOps = Array.isArray(shortcuts.write_ops) ? shortcuts.write_ops : [];
      const rOps = Array.isArray(shortcuts.readonly_ops) ? shortcuts.readonly_ops : [];
      if (wOps.length > 0 || rOps.length > 0) {
        body.appendChild(el("div", "oo-sec-title", "授权快捷能力"));
        const bar = el("div", "oo-actions");
        const formHost = el("div", "oo-inline-form-host");

        const rlsLocks = (card.actor && card.actor.rls_tags && typeof card.actor.rls_tags === "object")
          ? card.actor.rls_tags
          : {};
        const openShortcutForm = (targetName, readonly, schema, desc) => {
          formHost.textContent = "";
          if (formHost.children) formHost.children.length = 0;
          const props = schema && schema.properties ? Object.keys(schema.properties) : [];
          if (props.length === 0) {
            writePromptToComposer(
              readonly ? `请调用只读服务 ${targetName}，参数：{}` : `请先用 dry_run_action 预演 ${targetName}，参数：{}`
            );
            return;
          }
          formHost.appendChild(buildSchemaForm({
            targetName,
            readonly,
            inputSchema: schema,
            initialParams: {},
            lockedFields: rlsLocks,
            description: desc,
            onClose: () => { formHost.textContent = ""; if (formHost.children) formHost.children.length = 0; }
          }));
        };

        for (const op of rOps) {
          const targetName = `${op.service}.${op.operation}`;
          const btn = el("button", "oo-btn", `🔍 ${targetName}`);
          btn.type = "button";
          if (op.description) btn.title = String(op.description);
          btn.addEventListener("click", () => openShortcutForm(targetName, true, op.input_schema, op.description));
          bar.appendChild(btn);
        }
        for (const op of wOps) {
          const btn = el("button", "oo-btn", `⚡ ${op.name}`);
          btn.type = "button";
          if (op.description) btn.title = String(op.description);
          btn.addEventListener("click", () => openShortcutForm(op.name, false, op.input_schema, op.description));
          bar.appendChild(btn);
        }
        body.appendChild(bar);
        body.appendChild(formHost);
      }
    }

    function renderEntityPayload(body, card) {
      const p = card.payload || {};
      if (p.view === "detail") {
        // FSM State Rail
        if (p.fsm && p.fsm.transitions) {
          body.appendChild(el("div", "oo-sec-title", `状态机（${p.fsm.status_field || "status"}）`));
          const rail = el("div", "oo-fsm");
          const nextSet = new Set(p.fsm.legal_next || []);
          for (const st of Object.keys(p.fsm.transitions)) {
            let cls = "oo-fsm-st";
            if (st === p.fsm.current) cls += " oo-fsm-cur";
            else if (nextSet.has(st)) cls += " oo-fsm-next";
            const suffix = st === p.fsm.current ? " ●" : nextSet.has(st) ? " →" : "";
            rail.appendChild(el("span", cls, st + suffix));
          }
          body.appendChild(rail);
        }

        // Field Grid
        body.appendChild(el("div", "oo-sec-title", "实体字段"));
        const grid = el("div", "oo-grid");
        for (const f of (p.fields || [])) {
          const kv = el("div", "oo-kv");
          const kRow = el("div", "oo-kv-k");
          kRow.appendChild(el("span", "", f.name));
          if (f.masked) kRow.appendChild(el("span", "oo-badge oo-badge-mask", "🔒 masked"));
          if (f.rls) kRow.appendChild(el("span", "oo-badge", "RLS"));
          if (f.ref_target) kRow.appendChild(el("span", "oo-badge", `→ ${f.ref_target}`));
          kv.appendChild(kRow);
          kv.appendChild(el("div", "oo-kv-v", formatValue(f.value)));
          grid.appendChild(kv);
        }
        body.appendChild(grid);

        // Available Entity Actions (FSM-filtered & danger-styled, with inline param form)
        const avail = Array.isArray(p.available_actions) ? p.available_actions : [];
        if (avail.length > 0) {
          body.appendChild(el("div", "oo-sec-title", "本对象可用动作"));
          const bar = el("div", "oo-actions");
          const entFormHost = el("div", "oo-inline-form-host");
          for (const a of avail) {
            const isDanger = a.style === "danger" || a.requires_confirm === true;
            const cls = isDanger ? "oo-btn oo-btn-danger" : (a.style === "secondary" ? "oo-btn" : "oo-btn oo-btn-primary");
            const btn = el("button", cls, isDanger ? `⚠ ${a.action}` : `⚡ ${a.action}`);
            btn.type = "button";
            if (a.description) btn.title = String(a.description);
            btn.addEventListener("click", () => {
              const schemaProps = a.input_schema && a.input_schema.properties ? Object.keys(a.input_schema.properties) : [];
              const prefill = a.prefill && typeof a.prefill === "object" ? a.prefill : { [p.primary_key_field]: p.primary_key };
              if (schemaProps.length > 0) {
                entFormHost.textContent = "";
                if (entFormHost.children) entFormHost.children.length = 0;
                const rlsLocks = (card.actor && card.actor.rls_tags && typeof card.actor.rls_tags === "object")
                  ? card.actor.rls_tags
                  : {};
                entFormHost.appendChild(buildSchemaForm({
                  targetName: a.action,
                  readonly: false,
                  inputSchema: a.input_schema,
                  initialParams: prefill,
                  lockedFields: { ...rlsLocks, ...prefill },
                  description: a.description,
                  onClose: () => { entFormHost.textContent = ""; if (entFormHost.children) entFormHost.children.length = 0; }
                }));
              } else {
                writePromptToComposer(
                  `请先用 dry_run_action 预演 ${a.action}，参数：${JSON.stringify(prefill)}`,
                  btn
                );
              }
            });
            bar.appendChild(btn);
          }
          body.appendChild(bar);
          body.appendChild(entFormHost);
        }
        return;
      }

      if (p.view === "aggregate") {
        body.appendChild(el("div", "oo-sec-title", "汇总指标"));
        const grid = el("div", "oo-grid");
        for (const m of (p.metrics || [])) {
          const kv = el("div", "oo-kv");
          kv.appendChild(el("div", "oo-kv-k", `${m.key} (${m.op}(${m.field}))`));
          kv.appendChild(el("div", "oo-kv-v", formatValue(m.value)));
          grid.appendChild(kv);
        }
        body.appendChild(grid);
        return;
      }

      // table view
      const cols = Array.isArray(p.columns) ? p.columns : [];
      const rows = Array.isArray(p.rows) ? p.rows : [];
      if (rows.length === 0) {
        body.appendChild(el("div", "oo-kv", "无匹配记录"));
        return;
      }
      const tbl = el("table", "oo-table");
      const thead = document.createElement("thead");
      const trH = document.createElement("tr");
      for (const c of cols) {
        trH.appendChild(el("th", "", c.masked ? `🔒 ${c.name}` : c.name));
      }
      thead.appendChild(trH);
      tbl.appendChild(thead);

      const tbody = document.createElement("tbody");
      for (const r of rows) {
        const tr = document.createElement("tr");
        for (const c of cols) {
          const txt = formatValue(r[c.name]);
          const td = el("td", txt.length > 28 ? "oo-cell-wrap" : "", txt);
          if (txt.length > 28) td.title = txt;
          tr.appendChild(td);
        }
        tbody.appendChild(tr);
      }
      tbl.appendChild(tbody);
      const tblWrap = el("div", "oo-table-wrap");
      tblWrap.appendChild(tbl);
      body.appendChild(tblWrap);
    }

    const PHASE_LABELS = {
      readonly_result: "只读结果",
      form: "参数表单",
      dry_run_preview: "沙盘预览",
      committed: "已提交",
      rejected: "规则拦截",
    };

    function formatActorRole(role) {
      if (!role) return "";
      return role === "__public__" ? "公开服务台" : String(role);
    }

    function orderedParamEntries(params, inputSchema) {
      const entries = [];
      const seen = new Set();
      const props = inputSchema && inputSchema.properties && typeof inputSchema.properties === "object"
        ? Object.keys(inputSchema.properties)
        : [];
      for (const k of props) {
        if (Object.prototype.hasOwnProperty.call(params, k)) {
          entries.push([k, params[k]]);
          seen.add(k);
        }
      }
      for (const [k, v] of Object.entries(params)) {
        if (!seen.has(k)) entries.push([k, v]);
      }
      return entries;
    }

    function renderServicePayload(body, card) {
      const p = card.payload || {};
      const phase = p.phase || "readonly_result";

      // Status strip
      const strip = el("div", "oo-item-top");
      const phaseCls = phase === "rejected"
        ? "oo-badge oo-badge-err"
        : phase === "dry_run_preview"
          ? "oo-badge oo-badge-warn"
          : "oo-badge oo-badge-service";
      strip.appendChild(el("span", phaseCls, PHASE_LABELS[phase] || phase.toUpperCase()));
      if (p.invariants_passed === true) strip.appendChild(el("span", "oo-badge oo-badge-live", "✓ @invariant 全通过"));
      if (p.invariants_passed === false) strip.appendChild(el("span", "oo-badge oo-badge-err", "✗ 规则拦截"));
      if (p.run_id) strip.appendChild(el("span", "oo-badge oo-badge-mask", `run:${p.run_id}`));
      if (p.params_hash) strip.appendChild(el("span", "oo-badge oo-badge-mask", `params:${p.params_hash}`));
      if (p.diff_hash) strip.appendChild(el("span", "oo-badge oo-badge-mask", `diff:${p.diff_hash}`));
      body.appendChild(strip);

      // Error banner
      if (p.error) {
        const errBox = el("div", "oo-item");
        errBox.appendChild(el("strong", "", `[${p.error.code || "ERROR"}] `));
        errBox.appendChild(el("span", "", p.error.message || ""));
        body.appendChild(errBox);
      }

      const targetInfo = p.target || {};
      const targetName = String(targetInfo.name || card.title || "service");
      const isReadonly = Boolean(targetInfo.readonly || phase === "readonly_result");

      const rlsLocks = (card.actor && card.actor.rls_tags && typeof card.actor.rls_tags === "object")
        ? card.actor.rls_tags
        : {};
      // Phase === "form": render live interactive schema form immediately
      if (phase === "form") {
        body.appendChild(buildSchemaForm({
          targetName,
          readonly: isReadonly,
          inputSchema: p.input_schema,
          initialParams: p.params || {},
          lockedFields: rlsLocks,
          description: targetInfo.description || ""
        }));
        return;
      }

      // Parameters (with inline "✎ 修改参数重调" editable form toggle!)
      const hasParams = p.params && Object.keys(p.params).length > 0;
      const hasSchemaProps = p.input_schema && p.input_schema.properties && Object.keys(p.input_schema.properties).length > 0;
      if (hasParams) {
        body.appendChild(el("div", "oo-sec-title", "调用参数"));
        const grid = el("div", "oo-grid");
        for (const [k, v] of orderedParamEntries(p.params, p.input_schema)) {
          const kv = el("div", "oo-kv");
          kv.appendChild(el("div", "oo-kv-k", k));
          kv.appendChild(el("div", "oo-kv-v", formatValue(v)));
          grid.appendChild(kv);
        }
        body.appendChild(grid);
      }
      if (hasParams || hasSchemaProps) {
        const editBar = el("div", "oo-actions");
        const editBtn = el("button", "oo-btn", "✎ 修改参数重调");
        editBtn.type = "button";
        const editHost = el("div", "oo-inline-form-host");
        let isOpen = false;
        editBtn.addEventListener("click", () => {
          isOpen = !isOpen;
          editHost.textContent = "";
          if (editHost.children) editHost.children.length = 0;
          if (isOpen) {
            editHost.appendChild(buildSchemaForm({
              targetName,
              readonly: isReadonly,
              inputSchema: p.input_schema,
              initialParams: p.params || {},
              lockedFields: rlsLocks,
              description: targetInfo.description || "",
              onClose: () => {
                isOpen = false;
                editHost.textContent = "";
                if (editHost.children) editHost.children.length = 0;
              }
            }));
          }
        });
        editBar.appendChild(editBtn);
        body.appendChild(editBar);
        body.appendChild(editHost);
      }

      // Return value
      if (p.return_value !== null && p.return_value !== undefined) {
        body.appendChild(el("div", "oo-sec-title", "返回结果"));
        if (typeof p.return_value === "object" && !Array.isArray(p.return_value)) {
          const grid = el("div", "oo-grid");
          for (const [k, v] of Object.entries(p.return_value)) {
            const kv = el("div", "oo-kv");
            kv.appendChild(el("div", "oo-kv-k", k));
            kv.appendChild(el("div", "oo-kv-v", formatValue(v)));
            grid.appendChild(kv);
          }
          body.appendChild(grid);
        } else {
          body.appendChild(el("div", "oo-kv", formatValue(p.return_value)));
        }
      }

      // Field-level Diff table (dry_run_preview & committed)
      const diffs = Array.isArray(p.diffs) ? p.diffs : [];
      if (diffs.length > 0) {
        body.appendChild(el("div", "oo-sec-title", `数据变更 Diff（${diffs.length} 个对象）`));
        const tbl = el("table", "oo-table");
        const thead = document.createElement("thead");
        const trH = document.createElement("tr");
        for (const h of ["操作", "实体", "字段", "变更前 → 变更后"]) trH.appendChild(el("th", "", h));
        thead.appendChild(trH);
        tbl.appendChild(thead);
        const tbody = document.createElement("tbody");
        for (const d of diffs) {
          const changes = Array.isArray(d.changes) && d.changes.length > 0
            ? d.changes
            : [{ field: "—", before: null, after: null, masked: false }];
          for (const ch of changes) {
            const tr = document.createElement("tr");
            tr.appendChild(el("td", "", d.op || "UPDATE"));
            tr.appendChild(el("td", "", `${d.entity_type}:${d.entity_id}`));
            tr.appendChild(el("td", "", ch.masked ? `🔒 ${ch.field}` : ch.field));
            const tdVal = document.createElement("td");
            if (d.op === "CREATE") {
              tdVal.appendChild(el("span", "oo-diff-add", formatValue(ch.after)));
            } else if (d.op === "DELETE") {
              tdVal.appendChild(el("span", "oo-diff-del", formatValue(ch.before)));
            } else {
              tdVal.appendChild(el("span", "oo-diff-del", formatValue(ch.before)));
              tdVal.appendChild(el("span", "oo-diff-arrow", "→"));
              tdVal.appendChild(el("span", "oo-diff-add", formatValue(ch.after)));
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

      // Post-Commit dispatched WorkItems
      const disp = Array.isArray(p.dispatched) ? p.dispatched : [];
      if (disp.length > 0) {
        body.appendChild(el("div", "oo-sec-title", `Post-Commit 自动推送（${disp.length}）`));
        for (const d of disp) {
          body.appendChild(el("div", "oo-kv", `${d.item_id} → ${d.to_target} (${d.handler || ""})`));
        }
      }
    }

    function parseCardFromPre(pre) {
      const code = pre.querySelector("code");
      const raw = (code ? code.textContent : pre.textContent) || "";
      const trimmed = raw.trim();
      if (!trimmed.startsWith("{") || !trimmed.includes(CARD_SCHEMA)) return null;
      const isTagged = code && /language-oo-card\b/.test(code.className || "");
      try {
        const obj = JSON.parse(trimmed);
        if (obj && obj.schema === CARD_SCHEMA && ["role", "entity", "service"].includes(obj.card_type)) {
          return { card: obj, raw: trimmed, tagged: !!isTagged };
        }
      } catch {
        return null;
      }
      return null;
    }

    function renderCardElement(card, rawJson) {
      const wrap = el("div", WRAP_CLASS + (card.mode === "sandbox" ? " oo-sandbox" : ""));
      wrap.setAttribute("data-oo-card-type", card.card_type);
      wrap.setAttribute("data-oo-card-mode", card.mode || "live");

      const head = el("div", "oo-head");
      head.appendChild(el("span", `oo-badge oo-badge-${card.card_type}`, card.card_type.toUpperCase()));
      head.appendChild(el("span", "oo-title", card.title || card.card_type));
      if (card.mode === "sandbox") {
        head.appendChild(el("span", "oo-badge oo-badge-sandbox", "SANDBOX 沙盘"));
      } else {
        head.appendChild(el("span", "oo-badge oo-badge-live", "LIVE"));
      }

      const btnCard = el("button", "oo-btn oo-btn-on", "卡片");
      btnCard.type = "button";
      btnCard.setAttribute("aria-pressed", "true");
      const btnJson = el("button", "oo-btn", "JSON");
      btnJson.type = "button";
      btnJson.setAttribute("aria-pressed", "false");
      head.append(btnCard, btnJson);
      wrap.appendChild(head);

      // Sub-header: Actor + RLS tags + non-redundant subtitle
      const sub = el("div", "oo-subbar");
      const actor = card.actor || {};
      const roleDisplay = formatActorRole(actor.role);
      sub.appendChild(el("span", "", roleDisplay ? `${card.ontology || ""} · ${roleDisplay}` : (card.ontology || "")));
      if (actor.rls_tags && Object.keys(actor.rls_tags).length > 0) {
        const rlsText = Object.entries(actor.rls_tags).map(([k, v]) => `${k}=${v}`).join(", ");
        sub.appendChild(el("span", "oo-badge", `RLS: ${rlsText}`));
      }
      if (card.subtitle) {
        const dupMeta = card.ontology && card.subtitle.includes(card.ontology) && (card.subtitle.includes("LIVE") || card.subtitle.includes("SANDBOX"));
        if (!dupMeta) sub.appendChild(el("span", "", card.subtitle));
      }
      wrap.appendChild(sub);

      const body = el("div", "oo-body");
      if (card.card_type === "role") renderRolePayload(body, card);
      else if (card.card_type === "entity") renderEntityPayload(body, card);
      else if (card.card_type === "service") renderServicePayload(body, card);

      // Card-level interactions footer
      if (Array.isArray(card.interactions) && card.interactions.length > 0) {
        const bar = el("div", "oo-actions");
        for (const intent of card.interactions) bar.appendChild(renderActionButton(intent));
        body.appendChild(bar);
      }

      const jsonPre = el("pre", "oo-json", rawJson);
      jsonPre.style.display = "none";

      btnCard.addEventListener("click", () => {
        body.style.display = "";
        jsonPre.style.display = "none";
        btnCard.classList.add("oo-btn-on");
        btnJson.classList.remove("oo-btn-on");
        btnCard.setAttribute("aria-pressed", "true");
        btnJson.setAttribute("aria-pressed", "false");
      });
      btnJson.addEventListener("click", () => {
        body.style.display = "none";
        jsonPre.style.display = "";
        btnJson.classList.add("oo-btn-on");
        btnCard.classList.remove("oo-btn-on");
        btnJson.setAttribute("aria-pressed", "true");
        btnCard.setAttribute("aria-pressed", "false");
      });

      wrap.append(body, jsonPre);
      return wrap;
    }

    function findHostCodeHeader(pre) {
      let cur = pre;
      for (let depth = 0; depth < 2 && cur; depth += 1) {
        const parent = cur.parentNode;
        if (!parent || !parent.children || parent.children.length !== 2) {
          cur = parent;
          continue;
        }
        const sibling = parent.children[0] === cur ? null : parent.children[0];
        if (sibling && parent.children[1] === cur) {
          const txt = String(sibling.textContent || "").trim();
          const hasLabel = /^(代码块|code|oo-card|json)$/i.test(txt);
          const hasButtons = typeof sibling.querySelector === "function"
            ? Boolean(sibling.querySelector("button"))
            : (Array.isArray(sibling.children) && sibling.children.some((c) => c.tagName === "BUTTON"));
          if (txt.length <= 32 && (hasLabel || (hasButtons && txt.length <= 16))) {
            return sibling;
          }
        }
        cur = parent;
      }
      return null;
    }

    function processBlock(pre, parsed) {
      const parent = pre.parentNode;
      if (!parent) return;
      ensureStyles();
      const wrap = renderCardElement(parsed.card, parsed.raw);
      const prevDisplay = pre.style.display;
      const hostHeader = findHostCodeHeader(pre);
      const prevHeaderDisplay = hostHeader ? hostHeader.style.display : null;
      parent.insertBefore(wrap, pre);
      pre.style.display = "none";
      if (hostHeader) hostHeader.style.display = "none";
      processed.set(pre, {
        wrap,
        raw: parsed.raw,
        cleanup: () => {
          if (wrap.isConnected) wrap.remove();
          pre.style.display = prevDisplay;
          if (hostHeader) hostHeader.style.display = prevHeaderDisplay;
          processed.delete(pre);
        }
      });
    }

    function cleanupStale() {
      for (const [pre, rec] of [...processed.entries()]) {
        if (!pre.isConnected || !rec.wrap.isConnected || pre.parentElement !== rec.wrap.parentElement) {
          rec.cleanup();
        }
      }
    }

    function scan() {
      cleanupStale();
      for (const pre of document.querySelectorAll("pre")) {
        if (pre.closest("." + WRAP_CLASS)) continue;
        const parsed = parseCardFromPre(pre);
        if (!parsed) continue;
        const existing = processed.get(pre);
        if (existing) {
          if (existing.raw !== parsed.raw) {
            existing.cleanup();
            processBlock(pre, parsed);
          }
          continue;
        }
        processBlock(pre, parsed);
      }
    }

    function apply(ctx) {
      ctx.effect(() => {
        ensureStyles();
        scan();
        let scanRaf = 0;
        const scheduleScan = () => {
          if (scanRaf) return;
          scanRaf = requestAnimationFrame(() => {
            scanRaf = 0;
            scan();
          });
        };
        const timer = setInterval(scan, 1500);
        const observer = new MutationObserver(scheduleScan);
        observer.observe(document.body, { childList: true, subtree: true, characterData: true });
        return () => {
          if (scanRaf) cancelAnimationFrame(scanRaf);
          clearInterval(timer);
          observer.disconnect();
          for (const rec of [...processed.values()]) rec.cleanup();
          if (styleEl && styleEl.isConnected && styleEl.parentNode) styleEl.parentNode.removeChild(styleEl);
          styleEl = null;
        };
      });
    }

    exports.VERSION = VERSION;
    exports.apply = apply;
    exports.name = "openontology-m0-cards";
    exports.renderCardElement = renderCardElement;
    exports.processBlock = processBlock;
    exports.processed = processed;
    return module.exports;
  }
});
