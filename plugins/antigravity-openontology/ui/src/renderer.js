/**
 * OpenOntology M0 Native MCP App Renderer (SEP-1865 · 中文业务界面版).
 *
 * Pure DOM + host bridge abstraction (`bridge.callServerTool`, `bridge.sendMessage`)
 * so the exact same code runs inside Antigravity's isolated MCP App iframe AND
 * inside fast headless Node unit tests.
 */

export const CARD_SCHEMA = "oo.card/v1";
import { buildModelFocusContext, buildQuickApproveButton, createFocusSyncManager, formatSandboxSyncDisplay, mountMailboxAssigneeList, renderPendingRemoteBar } from "./focus_sync.js";
import { createSwitcherCallbacks, recordRecentIdentity, renderIdentitySwitcher } from "./switcher.js";
export { buildModelFocusContext };

export const CARD_TYPE_LABELS = {
  role: "岗位工作台",
  entity: "业务单据",
  service: "业务办理",
  mailbox: "任务收件箱",
};

export const PHASE_LABELS = {
  readonly_result: "查询结果",
  form: "信息填写",
  dry_run_preview: "变更预演核对",
  committed: "已提交生效",
  rejected: "校验未通过",
};

// Universal framework & WorkItem states only (domain states come from M1 state_labels / choice_labels)
export const STATUS_LABELS = {
  OPEN: "待处理",
  IN_PROGRESS: "处理中",
  COMPLETED: "已完成",
  REJECTED: "已驳回",
  CANCELLED: "已取消",
  open: "待处理",
  in_progress: "处理中",
  completed: "已完成",
  done: "已完成",
  rejected: "已驳回",
  cancelled: "已取消",
  DRAFT: "草稿",
  draft: "草稿",
  PENDING: "待审批",
  pending: "待处理",
  pending_approval: "待审批",
  confirmed: "已确认",
  APPROVED: "已批准",
  approved: "已批准",
  ACTIVE: "生效中",
  active: "正常",
  suspended: "已暂停",
  frozen: "已冻结",
  archived: "已归档",
  void: "已作废",
  voided: "已作废",
  closed: "已关闭",
  overdue: "已逾期",
  escalated: "超时已升级",
  SUCCEEDED: "已成功",
  FAILED: "已失败",
  DEAD_LETTER: "死信待处理",
  low: "低",
  normal: "普通",
  high: "高",
  urgent: "紧急",
};

export const COMMON_ENTITY_LABELS = {
  WorkItem: "协作待办",
};

export const COMMON_FIELD_LABELS = {
  org: "所属组织",
  item_id: "任务编号",
  status: "状态",
  priority: "优先级",
  name: "名称",
  created_at: "创建时间",
  updated_at: "更新时间",
  reason: "原因说明",
  resolution: "处理结论",
  description: "说明",
  note: "备注",
  notes: "备注",
  remark: "备注",
  summary: "任务摘要",
  claimed_by: "经办人",
  assignee_actor_id: "指定经办人",
  cancel_reason: "取消原因",
  lines: "明细行",
  items: "明细项",
};

const COMMON_ACTION_LABELS = {
  send_work_item: "发起内部协作",
};

export function formatEntityLabel(entityName, entityLabelsMap = null) {
  if (!entityName) return "";
  const raw = String(entityName);
  if (entityLabelsMap && entityLabelsMap[raw] && entityLabelsMap[raw] !== raw) {
    return String(entityLabelsMap[raw]);
  }
  return COMMON_ENTITY_LABELS[raw] || raw;
}

export function formatFieldLabel(fieldName, explicitLabel = "", fieldLabelsMap = null) {
  const raw = String(fieldName || "");
  if (explicitLabel && explicitLabel !== raw && /[\u4e00-\u9fff]/.test(String(explicitLabel))) {
    return String(explicitLabel);
  }
  if (fieldLabelsMap && fieldLabelsMap[raw] && fieldLabelsMap[raw] !== raw) {
    return String(fieldLabelsMap[raw]);
  }
  return COMMON_FIELD_LABELS[raw] || explicitLabel || raw;
}

export function formatRoleLabel(roleName, roleLabelsMap = null) {
  if (!roleName) return "";
  const raw = String(roleName);
  if (raw === "__public__") return "公开服务台";
  if (raw === "admin") return "系统管理员";
  if (roleLabelsMap && roleLabelsMap[raw] && roleLabelsMap[raw] !== raw) {
    return String(roleLabelsMap[raw]);
  }
  return raw;
}

const _PILL_DANGER_VALS = new Set([
  "urgent",
  "high",
  "overdue",
  "rejected",
  "REJECTED",
  "cancelled",
  "CANCELLED",
  "escalated",
  "failed",
  "FAILED",
  "dead_letter",
  "DEAD_LETTER",
  "suspended",
  "frozen",
  "void",
  "voided",
]);
const _PILL_WARN_VALS = new Set([
  "pending",
  "PENDING",
  "pending_approval",
  "draft",
  "DRAFT",
  "requested",
  "retrying",
  "open",
  "OPEN",
]);
const _PILL_INFO_VALS = new Set([
  "in_progress",
  "IN_PROGRESS",
  "confirmed",
  "approved",
  "APPROVED",
  "processing",
]);
const _PILL_OK_VALS = new Set([
  "completed",
  "COMPLETED",
  "done",
  "active",
  "ACTIVE",
  "closed",
  "succeeded",
  "SUCCEEDED",
]);

export function semanticPillClass(fieldName, rawVal) {
  if (fieldName !== "status" && fieldName !== "priority") return "";
  const s = String(rawVal ?? "").trim();
  if (!s) return "";
  if (_PILL_DANGER_VALS.has(s) || _PILL_DANGER_VALS.has(s.toLowerCase())) return "oo-pill oo-pill-danger";
  if (_PILL_WARN_VALS.has(s) || _PILL_WARN_VALS.has(s.toLowerCase())) return "oo-pill oo-pill-warn";
  if (_PILL_INFO_VALS.has(s) || _PILL_INFO_VALS.has(s.toLowerCase())) return "oo-pill oo-pill-info";
  if (_PILL_OK_VALS.has(s) || _PILL_OK_VALS.has(s.toLowerCase())) return "oo-pill oo-pill-ok";
  return "oo-pill oo-pill-muted";
}

function _extractNumericAmount(v) {
  if (typeof v === "number" && Number.isFinite(v)) return v;
  if (v && typeof v === "object" && typeof v.amount === "number" && Number.isFinite(v.amount)) return v.amount;
  return null;
}

function filterRedundantAliasColumns(cols, rows) {
  if (!Array.isArray(cols) || cols.length < 2 || !Array.isArray(rows) || rows.length === 0) return cols;
  const hasAmountTotal = cols.some((c) => c.name === "amount_total");
  if (!hasAmountTotal) return cols;
  return cols.filter((c) => {
    if (c.name !== "price") return true;
    const identical = rows.every((r) => {
      const a = _extractNumericAmount(r.price);
      const b = _extractNumericAmount(r.amount_total);
      return a !== null && b !== null && Math.abs(a - b) < 1e-6;
    });
    return !identical;
  });
}

export const DIFF_OP_LABELS = {
  CREATE: "新增",
  UPDATE: "修改",
  DELETE: "删除",
};

const WORKITEM_METHOD_LABELS = {
  start: "开始处理",
  release: "释放待办",
  complete: "标记完成",
  reject: "驳回待办",
  cancel: "取消待办",
};

const GENERIC_METHOD_LABELS = {
  confirm: "确认",
  cancel: "取消",
  approve: "审批通过",
  reject: "驳回",
  close: "关闭",
  void: "作废",
  start: "开始",
  complete: "完成",
};

const ENUM_VALUE_FIELDS = new Set([
  "status",
  "priority",
  "org",
  "decision",
]);

const LONG_TEXT_FIELD_RE = /(description|note|notes|remark|reason|resolution|summary|comment|detail|content)/i;

export function formatActorRole(role) {
  if (!role) return "";
  return role === "__public__" ? "公开服务台" : String(role);
}

export function formatStatus(status, customLabels = null) {
  if (!status) return "";
  const s = String(status);
  if (customLabels && typeof customLabels === "object") {
    if (customLabels[s]) return String(customLabels[s]);
    if (customLabels[s.toLowerCase()]) return String(customLabels[s.toLowerCase()]);
  }
  return STATUS_LABELS[s] || STATUS_LABELS[s.toLowerCase()] || s;
}

export function formatSubtitle(subtitle, stateLabels = null) {
  if (!subtitle) return "";
  const s = String(subtitle);
  return s.replace(/当前状态：([A-Za-z0-9_]+)/g, (_m, st) => `当前状态：${formatStatus(st, stateLabels)}`);
}

/**
 * Derive a concise Chinese label for an action/operation button from its Chinese
 * description (text before `：` / `:` / `。`), falling back cleanly to the name.
 */
export function formatActionLabel(name, description) {
  const rawName = String(name || "");
  const hasDot = rawName.includes(".");
  const owner = hasDot ? rawName.split(".")[0] : "";
  const method = hasDot ? rawName.split(".").pop() : rawName;
  const isWorkItemOwner = owner === "WorkItem" || /WorkOrder$|ApprovalCard$/.test(owner);
  const desc = String(description || "").trim();
  if (desc && /[\u4e00-\u9fff]/.test(desc)) {
    let head = desc.split(/[：:。，,；;\n]/)[0].trim();
    head = head.replace(/[（(][^）)]*[）)]?/g, "").trim();
    if (head && head.length <= 24) return head;
    if (head) return head.slice(0, 23) + "…";
  }
  if (COMMON_ACTION_LABELS[rawName]) return COMMON_ACTION_LABELS[rawName];
  if (COMMON_ACTION_LABELS[method]) return COMMON_ACTION_LABELS[method];
  if (isWorkItemOwner && WORKITEM_METHOD_LABELS[method]) return WORKITEM_METHOD_LABELS[method];
  if (GENERIC_METHOD_LABELS[method]) return GENERIC_METHOD_LABELS[method];
  return rawName;
}

const CURRENCY_SYMBOLS = { CNY: "¥", RMB: "¥", USD: "$", EUR: "€", HKD: "HK$", GBP: "£", JPY: "¥" };
const ISO_TS_RE = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})(?::\d{2}(?:\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?$/;
const DECIMAL_STR_RE = /^-?(?:0|[1-9]\d*)(?:\.\d+)?$/;
const MONEY_FIELD_RE = /(?:amount|price|credit|balance|limit|fee|cost|paid|allocated|subtotal|revenue|tariff|refund|budget|debit|quota|cap|committed|spent|remaining|available|payable|receivable|total_amount|total_price|total_value|tax_amount|net_amount|gross_amount)/i;
const COUNT_FIELD_RE = /(?:qty|quantity|count|seats|calls|days|weight|hours|attempts|retries|lines)/i;
const YEAR_FIELD_RE = /(?:^year$|_year$|^fiscal_year$|^tax_year$|年份|年度|财年)/i;
const RATE_FIELD_RE = /(?:^rate$|_rate$|^ratio$|税率|比率|利率|折扣率)/i;
const CODE_OR_ID_FIELD_RE = /(?:^id$|_id$|^code$|_code$|^no$|_no$|account|phone|mobile|iban|card|zip|postal)/i;

function formatDecimalString(rawStr, forceDecimals = false) {
  const s = String(rawStr ?? "").trim();
  if (!DECIMAL_STR_RE.test(s)) return s;
  const neg = s.startsWith("-");
  const body = neg ? s.slice(1) : s;
  const dotIdx = body.indexOf(".");
  let intPart = dotIdx >= 0 ? body.slice(0, dotIdx) : body;
  let decPart = dotIdx >= 0 ? body.slice(dotIdx + 1) : "";
  if (forceDecimals) {
    if (decPart.length === 0) decPart = "00";
    else if (decPart.length === 1) decPart = `${decPart}0`;
  }
  const withCommas = intPart.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  const signed = neg ? `-${withCommas}` : withCommas;
  return decPart.length > 0 ? `${signed}.${decPart}` : signed;
}

function formatNumberWithCommas(num, forceDecimals = false) {
  if (!Number.isFinite(num)) return String(num);
  const fixed = forceDecimals || !Number.isInteger(num) ? num.toFixed(2) : String(num);
  return formatDecimalString(fixed, forceDecimals);
}

function formatIsoTimestampLocal(trimmed) {
  const m = ISO_TS_RE.exec(trimmed);
  if (!m) return null;
  const tz = m[3];
  if (tz) {
    const dt = new Date(trimmed);
    if (!Number.isNaN(dt.getTime())) {
      const pad = (n) => String(n).padStart(2, "0");
      return `${dt.getFullYear()}-${pad(dt.getMonth() + 1)}-${pad(dt.getDate())} ${pad(dt.getHours())}:${pad(dt.getMinutes())}`;
    }
  }
  return `${m[1]} ${m[2]}`;
}

function _parseScaledDecimal(raw, scale = 4) {
  const s = String(raw ?? "").trim();
  if (!DECIMAL_STR_RE.test(s)) return null;
  const neg = s.startsWith("-");
  const body = neg ? s.slice(1) : s;
  const [intP, decP = ""] = body.split(".");
  const padded = (decP + "0".repeat(scale)).slice(0, scale);
  const big = BigInt(intP) * BigInt(10 ** scale) + BigInt(padded);
  return neg ? -big : big;
}

function _formatScaledDecimal(bigVal, scale = 4) {
  const neg = bigVal < 0n;
  const abs = neg ? -bigVal : bigVal;
  const factor = BigInt(10 ** scale);
  const intPart = abs / factor;
  const fracRaw = String(abs % factor).padStart(scale, "0");
  // Round half-up to 2 decimals for display
  const roundFactor = BigInt(10 ** Math.max(0, scale - 2));
  const cents = (abs + roundFactor / 2n) / roundFactor;
  const cInt = cents / 100n;
  const cFrac = String(cents % 100n).padStart(2, "0");
  const str = `${neg ? "-" : ""}${cInt}.${cFrac}`;
  return formatDecimalString(str, true);
}

export function formatValue(val, fieldName = "", fieldLabel = "") {
  if (val === null || val === undefined) return "—";
  if (val === "") return "（空）";
  if (typeof val === "boolean") return val ? "是" : "否";
  const fnStr = String(fieldName || "");
  const flStr = String(fieldLabel || "");
  const isYearField = YEAR_FIELD_RE.test(fnStr) || YEAR_FIELD_RE.test(flStr);
  const isMoneyField = MONEY_FIELD_RE.test(fnStr) && !COUNT_FIELD_RE.test(fnStr) && !RATE_FIELD_RE.test(fnStr);
  if (typeof val === "number") {
    if (isYearField) return String(val);
    if (isMoneyField) return formatNumberWithCommas(val, true);
    if (Math.abs(val) >= 1000) return formatNumberWithCommas(val, false);
    return String(val);
  }
  if (typeof val === "string") {
    const trimmed = val.trim();
    const tsFmt = formatIsoTimestampLocal(trimmed);
    if (tsFmt) return tsFmt;
    if (DECIMAL_STR_RE.test(trimmed) && !CODE_OR_ID_FIELD_RE.test(fnStr)) {
      if (isYearField) return trimmed;
      if (isMoneyField) return formatDecimalString(trimmed, true);
      if (trimmed.includes(".")) {
        return RATE_FIELD_RE.test(fnStr) ? trimmed : formatDecimalString(trimmed, true);
      }
    }
    return val;
  }
  if (typeof val === "object" && !Array.isArray(val)) {
    if ((typeof val.amount === "number" || typeof val.amount === "string") && typeof val.currency === "string") {
      const sym = CURRENCY_SYMBOLS[val.currency.toUpperCase()] || `${val.currency} `;
      const amtFmt =
        typeof val.amount === "string"
          ? formatDecimalString(val.amount, true)
          : formatNumberWithCommas(val.amount, true);
      return `${sym}${amtFmt}`;
    }
    if (Object.keys(val).length === 0) return "—";
    try {
      return JSON.stringify(val);
    } catch {
      return String(val);
    }
  }
  if (Array.isArray(val)) {
    if (val.length === 0) return "—";
    if (val.every((x) => x && typeof x === "object" && !Array.isArray(x))) {
      const summaries = val.map((item, idx) => {
        const parts = Object.entries(item)
          .filter(([, v]) => v !== null && v !== undefined && v !== "")
          .slice(0, 4)
          .map(([k, v]) => formatValue(v, k));
        return `#${idx + 1} ${parts.join(" · ")}`;
      });
      return `${val.length} 条明细：${summaries.join("；")}`;
    }
    try {
      return JSON.stringify(val);
    } catch {
      return String(val);
    }
  }
  return String(val);
}

function isHiddenNoiseField(name, val) {
  if (name === "rls_scope" || name === "_entity_type") return true;
  if (name === "result_payload" && (val === null || val === undefined || val === "" || (typeof val === "object" && Object.keys(val).length === 0))) {
    return true;
  }
  if (name === "payload" && (val === null || val === undefined || val === "" || typeof val === "object")) {
    return true;
  }
  return false;
}

export function orderedParamEntries(params, inputSchema) {
  const entries = [];
  const seen = new Set();
  const props =
    inputSchema && inputSchema.properties && typeof inputSchema.properties === "object"
      ? Object.keys(inputSchema.properties)
      : [];
  for (const k of props) {
    if (Object.prototype.hasOwnProperty.call(params, k)) {
      entries.push([k, params[k]]);
      seen.add(k);
    }
  }
  for (const [k, v] of Object.entries(params || {})) {
    if (!seen.has(k)) entries.push([k, v]);
  }
  return entries;
}

export function resolveArrayItemObjectSchema(propSchema, rootSchema) {
  if (!propSchema || typeof propSchema !== "object") return null;
  let arrSchema = propSchema;
  if (arrSchema.type !== "array" && Array.isArray(arrSchema.anyOf)) {
    const found = arrSchema.anyOf.find((s) => s && s.type === "array");
    if (found) arrSchema = found;
  }
  if (arrSchema.type !== "array" || !arrSchema.items || typeof arrSchema.items !== "object") return null;
  let itemSchema = arrSchema.items;
  if (typeof itemSchema.$ref === "string") {
    const refName = itemSchema.$ref.split("/").pop();
    const defs = (rootSchema && (rootSchema.$defs || rootSchema.definitions)) || {};
    if (refName && defs[refName] && typeof defs[refName] === "object") {
      itemSchema = defs[refName];
    }
  }
  if (itemSchema && itemSchema.properties && typeof itemSchema.properties === "object" && Object.keys(itemSchema.properties).length > 0) {
    return itemSchema;
  }
  return null;
}

export function resolvePropType(propSchema) {
  if (!propSchema || typeof propSchema !== "object") return "string";
  if (Array.isArray(propSchema["x-oo-options"]) && propSchema["x-oo-options"].length > 0) return "ref_select";
  if (Array.isArray(propSchema.enum) && propSchema.enum.length > 0) return "enum";
  if (propSchema.format === "decimal") return "decimal";
  if (propSchema.type) return String(propSchema.type);
  if (Array.isArray(propSchema.anyOf)) {
    const hasNum = propSchema.anyOf.some((s) => s && s.type === "number");
    const hasPatternStr = propSchema.anyOf.some((s) => s && s.type === "string" && typeof s.pattern === "string");
    if (hasNum && hasPatternStr) return "decimal";
    const nonNull = propSchema.anyOf.find((s) => s && s.type && s.type !== "null");
    if (nonNull) return String(nonNull.type);
  }
  return "string";
}

export function inferSchemaFromParams(params) {
  const props = {};
  const req = [];
  if (!params || typeof params !== "object") {
    return { type: "object", properties: props, required: req };
  }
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

/**
 * Extract an ``oo.card/v1`` object (and optional sessions list) from an MCP
 * ``CallToolResult`` (either ``structuredContent`` or text JSON fallback).
 */
export function extractToolPayload(toolResult) {
  if (!toolResult || typeof toolResult !== "object") {
    return { ok: false, card: null, sessions: null, data: null, error: null };
  }
  let raw = toolResult.structuredContent;
  if (!raw && Array.isArray(toolResult.content)) {
    const txtBlock = toolResult.content.find((c) => c && c.type === "text" && typeof c.text === "string");
    if (txtBlock) {
      try {
        raw = JSON.parse(txtBlock.text);
      } catch {
        raw = null;
      }
    }
  }
  if (!raw || typeof raw !== "object") {
    return { ok: !toolResult.isError, card: null, sessions: null, data: null, error: null };
  }

  const data = raw.data && typeof raw.data === "object" ? raw.data : raw;
  let card = null;
  if (raw.card && raw.card.schema === CARD_SCHEMA) {
    card = raw.card;
  } else if (data.card && data.card.schema === CARD_SCHEMA) {
    card = data.card;
  } else if (raw.schema === CARD_SCHEMA) {
    card = raw;
  }

  const sessions = Array.isArray(data.sessions) ? data.sessions : null;
  const error =
    raw.ok === false
      ? { code: raw.error || "ERROR", message: raw.message || "操作失败" }
      : null;

  return {
    ok: raw.ok !== false && !toolResult.isError,
    card,
    sessions,
    data,
    error,
  };
}

export function buildSyncMessage(card) {
  const actor = card.actor || {};
  const p = card.payload || {};
  const rLabels = p.role_labels && typeof p.role_labels === "object" ? p.role_labels : {};
  const roleDisplay = (p.role && p.role.display_name) || formatRoleLabel(actor.role, rLabels) || "当前岗位";
  const ontoDisplay = card.ontology_label || p.ontology_label || card.ontology || "当前业务";
  const scope = `${ontoDisplay} · ${roleDisplay}`;
  const phase = p.phase || "";
  const targetName = (p.target && p.target.name) || card.title || "当前操作";

  if (p.error || phase === "rejected") {
    const code = (p.error && p.error.code) || "RULE_REJECTED";
    const msg = (p.error && p.error.message) || "触发业务规则拦截";
    return `我在卡片中执行「${targetName}」时被业务规则拦截：[${code}] ${msg}（${scope}），请帮我分析原因并告诉我下一步该怎么处理。`;
  }
  if (phase === "dry_run_preview") {
    return `我已在卡片中完成「${targetName}」的沙盘试算预览（${scope}），请结合试算结果继续。`;
  }
  if (phase === "committed") {
    const ret = p.return_value !== null && p.return_value !== undefined ? `，返回：${formatValue(p.return_value)}` : "";
    return `我已在卡片中提交「${targetName}」并生效${ret}（${scope}），请结合最新业务状态继续。`;
  }
  if (phase === "readonly_result") {
    return `我已在卡片中完成「${targetName}」查询（${scope}），请结合查询结果继续。`;
  }
  return `我当前在卡片中查看「${card.title || "业务卡片"}」（${scope}），请结合最新业务状态继续。`;
}

function splitServiceTarget(targetName) {
  const s = String(targetName || "");
  const dot = s.indexOf(".");
  if (dot > 0 && dot < s.length - 1) {
    return { service: s.slice(0, dot), operation: s.slice(dot + 1) };
  }
  return { service: s, operation: s };
}

export function createM0CardController({ root, doc, bridge }) {
  const documentRef = doc || root.ownerDocument || globalThis.document;
  const state = {
    currentCard: null,
    history: [],
    sessions: [],
    activeSessionId: null,
    loadingText: "",
    banner: null,
    rawFallback: null,
    activeRelTabByKey: new Map(), dismissedReplies: new Set(), lastCommittedCard: null,
    focusSeq: 0, isFormDirty: false, pendingRemoteCard: null, hideSessionBar: false,
    switcherMode: "directory", identityRoster: null, _switcherOpen: false, _switcherUi: null,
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
      (c) => { state.isFormDirty = false; state.pendingRemoteCard = null; pushCard(c); },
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

  function pushCard(card, { replaceTop = false, keepBanner = false } = {}) {
    if (!card || card.schema !== CARD_SCHEMA) return;
    if (
      (card.card_type === "service" && card.payload?.phase === "committed") ||
      (card.card_type === "mailbox" && state.currentCard?.card_type === "mailbox")
    ) {
      state.writeGeneration = (state.writeGeneration || 0) + 1;
    }
    const prev = state.currentCard;
    // Role workbench & Mailbox home are root screens — always reset navigation stack
    if (card.card_type === "role" || card.card_type === "mailbox") {
      state.history = [];
    } else if (prev && prev.session_id && card.session_id && prev.session_id !== card.session_id) {
      // Cross-session switch always isolates navigation stack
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
      const replaceFailedService =
        prev.card_type === "service" &&
        card.card_type === "service" &&
        prev.payload?.phase === "rejected";
      if (!sameEntityDetail && !sameEntityTable && !replaceFailedService) {
        state.history.push({ ...prev, _ooWriteGen: prev._ooWriteGen ?? (state.writeGeneration || 0) });
        if (state.history.length > 15) state.history.shift();
      }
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
    state.loadingText = label || "正在处理，请稍候...";
    if (!opts.keepBanner) state.banner = null;
    if (bannerHost && state.isFormDirty) refreshBannerBar();
    else render();
    try {
      const res = await bridge.callServerTool({ name, arguments: args || {} });
      const parsed = extractToolPayload(res);
      state.loadingText = "";
      if (parsed.sessions) state.sessions = parsed.sessions;
      const seq = (parsed.data && parsed.data.focus_seq) || (res && res.structuredContent && res.structuredContent.focus_seq);
      if (typeof seq === "number") state.focusSeq = Math.max(state.focusSeq || 0, seq);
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
    }
  }

  async function executeWriteAction({ sessionId, action, params, niceLabel, directCommit = true }) {
    const sid = sessionId || state.activeSessionId;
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
    const committedCard = commitParsed.card;
    if (committedCard && committedCard.payload && committedCard.payload.phase === "committed") {
      state.lastCommittedCard = committedCard;
      const viewIntent = Array.isArray(committedCard.interactions)
        ? committedCard.interactions.find(
            (i) => i && String(i.id || "").startsWith("view_after_") && i.execution && i.execution.tool === "query_objects"
          )
        : null;
      if (viewIntent) {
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

  function buildSchemaForm({
    sessionId,
    targetName,
    displayLabel,
    readonly,
    inputSchema,
    initialParams,
    lockedFields,
    description,
    requiresConfirm = false,
    mode = "live",
    onClose,
  }) {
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
    form.addEventListener("input", () => { state.isFormDirty = true; });
    form.addEventListener("change", () => { state.isFormDirty = true; });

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
        // Inside an inline Entity detail form, omit redundant locked PK/RLS inputs from UI while still submitting them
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
      const itemObjSchema = resolveArrayItemObjectSchema(fschema, schema);
      const isMaskedField = Boolean(fschema && fschema["x-oo-masked"]);
      const rawInitCandidate = fname in init ? init[fname] : fschema.default;
      const maskedRedactedInit = isMaskedField && rawInitCandidate === "***";
      const rawInit = maskedRedactedInit ? "" : rawInitCandidate;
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
        const qtyKey = Object.keys(itemProps).find((k) => /^(qty|quantity|count|num)$/i.test(k));
        const priceKey = Object.keys(itemProps).find((k) => /(unit_price|price|unit_cost)/i.test(k) && !RATE_FIELD_RE.test(k));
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

        const updateLineSummary = () => {
          if (rowEntries.length === 0) {
            summaryLine.textContent = "共 0 行明细";
            return;
          }
          if (qtyKey && priceKey) {
            let totalScaled = 0n;
            for (const re of rowEntries) {
              const q = _parseScaledDecimal(re.cellCtrls.get(qtyKey)?.ctrl?.value ?? "0", 4);
              const p = _parseScaledDecimal(re.cellCtrls.get(priceKey)?.ctrl?.value ?? "0", 4);
              if (q !== null && p !== null && q > 0n && p > 0n) {
                totalScaled += (q * p) / 10000n;
              }
            }
            summaryLine.textContent = `共 ${rowEntries.length} 行明细 · 预估合计：¥${_formatScaledDecimal(totalScaled, 4)}`;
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
              summaryLine.textContent = `共 ${rowEntries.length} 行明细 · 不含税合计：¥${_formatScaledDecimal(amtScaled, 4)} · 预估税额：¥${_formatScaledDecimal(taxScaled, 4)} · 价税合计：¥${_formatScaledDecimal(grand, 4)}`;
            } else {
              summaryLine.textContent = `共 ${rowEntries.length} 行明细 · 预估合计：¥${_formatScaledDecimal(amtScaled, 4)}`;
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
              const blank = el("option", "", "-- 请选择 --");
              blank.value = "";
              subCtrl.appendChild(blank);
              for (const item of opts) {
                const o = el("option", "", String(item.label || item.value));
                o.value = String(item.value);
                if (item.meta && item.meta.unit_price !== undefined) o.dataset.ooUnitPrice = String(item.meta.unit_price);
                if (seedObj && seedObj[subK] !== undefined && String(seedObj[subK]) === String(item.value)) o.selected = true;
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

        const isOptionalArray = !requiredSet.has(fname) || (Array.isArray(fschema.default) && fschema.default.length === 0);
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
          required: requiredSet.has(fname),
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
        if (!hasMatch) {
          const curHint = fschema["x-oo-current-value"] ? `（当前：${fschema["x-oo-current-value"]}）` : "";
          const blankOpt = el("option", "", `-- 请选择${curHint} --`);
          blankOpt.value = "";
          blankOpt.selected = true;
          ctrl.appendChild(blankOpt);
        }
        for (const item of opts) {
          const opt = el("option", "", String(item.label || item.value));
          opt.value = String(item.value);
          if (rawInit !== undefined && rawInit !== null && String(rawInit) === String(item.value)) {
            opt.selected = true;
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
        const initText =
          rawInit !== undefined && rawInit !== null
            ? typeof rawInit === "object"
              ? JSON.stringify(rawInit)
              : String(rawInit)
            : "";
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
          ctrl.placeholder = "暂无可选对象，请先登记对应记录或手动输入编号";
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
    const submitLabel = readonly
      ? "执行查询"
      : requiresConfirm
        ? "⚠ 预演并确认"
        : mode === "sandbox"
          ? "✓ 沙盘提交"
          : "✓ 提交";
    const submitBtn = el("button", requiresConfirm ? "oo-btn oo-btn-danger" : "oo-btn oo-btn-primary", submitLabel);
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
        else form.dispatchEvent ? form.dispatchEvent(new Event("submit", { cancelable: true })) : null;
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
      const doPreviewOnly = wantPreviewOnly || Boolean(requiresConfirm);
      wantPreviewOnly = Boolean(requiresConfirm);
      errBox.style.display = "none";
      errBox.textContent = "";
      const values = { ...hiddenLockedValues };
      for (const [fname, meta] of controls.entries()) {
        if (meta.ftype === "object_array") {
          const arrOut = [];
          for (let rIdx = 0; rIdx < meta.rowEntries.length; rIdx += 1) {
            const rowObj = {};
            let rowHasAny = false;
            for (const [subK, sm] of meta.rowEntries[rIdx].cellCtrls.entries()) {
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

  function renderWorkItemAction(intent, hostBox, resultSchema = null) {
    const cls =
      intent.style === "primary"
        ? "oo-btn oo-btn-primary"
        : intent.style === "danger"
          ? "oo-btn oo-btn-danger"
          : "oo-btn";
    const btn = el("button", cls, intent.label || "执行");
    btn.type = "button";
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
            isRejectOp ? "填写驳回/拒单原因" : rProps.length > 0 ? "填写处理回执表单" : "填写完成说明（可选）"
          )
        );
        const structCtrls = new Map();
        if (rProps.length > 0) {
          const rGrid = el("div", "oo-form-grid");
          for (const [rk, rs] of rProps) {
            const box = el("div", "oo-field");
            const lbl = String(rs?.description || rs?.title || formatFieldLabel(rk));
            box.appendChild(el("label", "oo-label", lbl + (rReq.has(rk) ? " *" : "")));
            const rtype = resolvePropType(rs);
            let c;
            if (rtype === "boolean") {
              const grp = el("div", "oo-bool-group");
              grp.setAttribute("data-oo-result-field", rk);
              let picked = typeof rs?.default === "boolean" ? rs.default : null;
              const yesBtn = el("button", "oo-bool-opt", "✓ 是 / 同意");
              yesBtn.type = "button";
              yesBtn.setAttribute("data-oo-bool-choice", "true");
              const noBtn = el("button", "oo-bool-opt", "✕ 否 / 驳回");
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
          el("label", "oo-label", isRejectOp ? "驳回 / 拒单原因 *" : rProps.length > 0 ? "补充备注（可选）" : "处理说明")
        );
        const inp = el("input", "oo-input");
        inp.type = "text";
        inp.style.width = "100%";
        inp.placeholder = isRejectOp
          ? "请输入驳回或拒单原因（必填）"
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
          isRejectOp ? "确认驳回" : "确认完成"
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
            errLine.textContent = "请填写驳回原因";
            errLine.style.display = "";
            return;
          }
          const finalParams = { ...execParams };
          if (structCtrls.size > 0) {
            const rp = {};
            for (const [rk, rm] of structCtrls.entries()) {
              if (rm.rtype === "boolean") {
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
        const btn = el("button", reqConf ? "oo-btn oo-btn-danger" : "oo-btn oo-btn-primary", reqConf ? `⚠ ${label}` : `⚡ ${label}`);
        btn.type = "button";
        btn.title = op.description ? `${op.description}（${op.name}）` : op.name;
        btn.addEventListener("click", () => openShortcutForm(op.name, label, false, op.input_schema, op.description, reqConf));
        bar.appendChild(btn);
      }
      for (const op of rOps) {
        const targetName = `${op.service}.${op.operation}`;
        const label = op.display_label || formatActionLabel(targetName, op.description);
        const btn = el("button", "oo-btn", `🔍 ${label}`);
        btn.type = "button";
        btn.title = op.description ? `${op.description}（${targetName}）` : targetName;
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
          const pBtn = el("button", "oo-pending-pill", `🔔 ${stDisp}${eDisp}：${ps.count} 条`);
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
        const sortedEntities = [...entities].sort((a, b) => {
          const aWi = a === "WorkItem" ? 1 : 0;
          const bWi = b === "WorkItem" ? 1 : 0;
          if (aWi !== bWi) return aWi - bWi;
          const ca = typeof entityCounts[a] === "number" ? entityCounts[a] : -1;
          const cb = typeof entityCounts[b] === "number" ? entityCounts[b] : -1;
          if (ca !== cb) return cb - ca;
          return a.localeCompare(b);
        });
        const shouldCollapseZero =
          sortedEntities.length > 6 && sortedEntities.some((e) => (entityCounts[e] ?? 0) > 0);
        const mainEntities = shouldCollapseZero
          ? sortedEntities.filter((e) => (entityCounts[e] ?? 0) > 0)
          : sortedEntities;
        const zeroEntities = shouldCollapseZero
          ? sortedEntities.filter((e) => (entityCounts[e] ?? 0) === 0)
          : [];

        const makeEntBtn = (ename) => {
          const dispName = formatEntityLabel(ename, entityLabels);
          const cnt = entityCounts[ename];
          const countSuffix = typeof cnt === "number" ? `（${cnt}）` : "";
          const eBtn = el("button", "oo-btn", `📋 ${dispName}${countSuffix}`);
          eBtn.type = "button";
          eBtn.title = dispName !== ename ? `${dispName}（${ename}）` : ename;
          eBtn.addEventListener("click", () =>
            invokeServerTool(
              "query_objects",
              { session_id: sid, entity: ename, limit: 20, view_mode: "table" },
              `正在查询 ${dispName}...`
            )
          );
          return eBtn;
        };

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

    // 3. 收到协作回执 & 待办收件箱（对外公开服务台不显示内部待办箱）
    if (!isPublicPortal) {
      const allReplies = Array.isArray(p.replies) ? p.replies : [];
      const replies = allReplies.filter((rwi) => !state.dismissedReplies.has(rwi.item_id));
      if (replies.length > 0) {
        body.appendChild(el("div", "oo-sec-title", `收到协作回执（${replies.length}）`));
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
              const vStr = typeof v === "object" ? JSON.stringify(v) : formatValue(v, k);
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
            if (rwi.item_id) state.dismissedReplies.add(rwi.item_id);
            render();
          });
          bar.appendChild(ackBtn);
          box.appendChild(bar);
          body.appendChild(box);
        }
      }

      const items = Array.isArray(inbox.items) ? inbox.items : [];
      if (items.length > 0) {
        body.appendChild(
          el(
            "div",
            "oo-sec-title",
            `协作待办收件箱（待处理 ${inbox.open_count ?? 0} · 处理中 ${inbox.in_progress_count ?? 0}）`
          )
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
          if (wi.operation) top.appendChild(el("span", "oo-badge", formatStatus(wi.operation)));
          box.appendChild(top);
          if (wi.summary) box.appendChild(el("div", "", wi.summary));
          if (Array.isArray(wi.actions) && wi.actions.length > 0) {
            const bar = el("div", "oo-actions");
            for (const act of wi.actions) bar.appendChild(renderWorkItemAction(act, box, wi.result_schema || null));
            box.appendChild(bar);
          }
          body.appendChild(box);
        }
      } else {
        body.appendChild(el("div", "oo-sec-title", "协作待办收件箱"));
        body.appendChild(el("div", "oo-kv", "暂无跨岗位指派待办"));
      }
    }

    // 4. 岗位操作指引（默认折叠，避免霸占首屏）
    const sops = Array.isArray(role.sops) ? role.sops : [];
    if (sops.length > 0) {
      const sopWrap = el("div", "oo-collapse-wrap");
      const sopToggle = el("button", "oo-btn", `📖 查看岗位操作指引（${sops.length}） ▸`);
      sopToggle.type = "button";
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
        sopToggle.textContent = `📖 查看岗位操作指引（${sops.length}） ${sopOpen ? "▾" : "▸"}`;
      });
      sopWrap.append(sopToggle, sopBody);
      body.appendChild(sopWrap);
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
      const kv = el("div", "oo-kv");
      for (const [k, v] of entries) {
        const lbl = formatFieldLabel(k, (extraLabels && extraLabels[k]) || "", fieldLabels);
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
      renderPayloadKv(box, wi.payload, wi.result_field_labels);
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
        const stCls = h.status === "REJECTED" ? "oo-badge oo-badge-danger" : "oo-badge oo-badge-ok";
        top.appendChild(el("span", stCls, formatStatus(h.status || "COMPLETED")));
        const fromDisp = h.from_role_label || formatRoleLabel(h.from_role, roleLabels);
        if (fromDisp) top.appendChild(el("span", "", `派单方：${fromDisp}`));
        box.appendChild(top);
        if (h.summary) box.appendChild(el("div", "", h.summary));
        const hRpVals = h.result_payload && typeof h.result_payload === "object"
          ? Object.values(h.result_payload).map((v) => String(v ?? "").trim())
          : [];
        const dupHRes = h.resolution && hRpVals.includes(String(h.resolution).trim());
        if (h.resolution && !dupHRes) box.appendChild(el("div", "oo-kv", `我的回执：${h.resolution}`));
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

      if (p.fsm && p.fsm.transitions) {
        body.appendChild(el("div", "oo-sec-title", "业务状态流转"));
        const rail = el("div", "oo-fsm");
        const nextSet = new Set(p.fsm.legal_next || []);
        for (const st of Object.keys(p.fsm.transitions)) {
          let cls = "oo-fsm-st";
          if (st === p.fsm.current) cls += " oo-fsm-cur";
          else if (nextSet.has(st)) cls += " oo-fsm-next";
          const suffix = st === p.fsm.current ? " ●" : nextSet.has(st) ? " →" : "";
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
        const rKv = el("div", "oo-kv");
        if (Array.isArray(latest.fields) && latest.fields.length > 0) {
          for (const rf of latest.fields) {
            rKv.appendChild(el("span", "oo-badge", `${formatFieldLabel(rf.key, rf.label)}：${formatValue(rf.value, rf.key)}`));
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
          kRow.appendChild(el("span", "oo-badge", `关联 ${refDisp}`));
        }
        kv.appendChild(kRow);
        const sbSync = formatSandboxSyncDisplay(card.mode, f.name, f.value);
        const valDisplay = sbSync
          ? sbSync.text
          : f.display_value
            ? String(f.display_value)
            : f.choice_labels && f.value !== null && f.value !== undefined && f.choice_labels[String(f.value)]
              ? String(f.choice_labels[String(f.value)])
              : ENUM_VALUE_FIELDS.has(f.name) && typeof f.value === "string"
                ? formatStatus(f.value, p.state_labels)
                : formatValue(f.value, f.name, fLabel);
        const vDiv = el("div", "oo-kv-v");
        const pillCls = sbSync ? sbSync.pillCls : semanticPillClass(f.name, f.value);
        if (pillCls) vDiv.appendChild(el("span", pillCls, valDisplay));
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
          btn.title = a.description ? `${a.description}（${a.action}）` : a.action;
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
                requiresConfirm: needsConfirm, mode: card.mode || "live", onClose: () => clearNode(entFormHost),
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
          const tbl = el("table", "oo-table");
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
              const tStateLabels = t.state_labels && typeof t.state_labels === "object" ? t.state_labels : p.state_labels;
              const txt = mappedRef
                ? mappedRef
                : c.choice_labels && rawV !== null && rawV !== undefined && c.choice_labels[String(rawV)]
                  ? String(c.choice_labels[String(rawV)])
                  : ENUM_VALUE_FIELDS.has(c.name) && typeof rawV === "string"
                    ? formatStatus(rawV, tStateLabels)
                    : formatValue(rawV, c.name, c.label || "");
              const td = el("td", txt.length > 28 ? "oo-cell-wrap" : "");
              const pillCls = !mappedRef ? semanticPillClass(c.name, rawV) : "";
              if (pillCls) td.appendChild(el("span", pillCls, txt));
              else td.textContent = txt;
              if (txt.length > 28) td.title = txt;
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
          tBtn.title = t.entity_type;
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
      for (const facet of facets) {
        if (!facet || !facet.field || !Array.isArray(facet.values) || facet.values.length === 0) continue;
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
    if (rows.length === 0) {
      body.appendChild(el("div", "oo-kv", "暂无匹配记录"));
      return;
    }
    const tbl = el("table", "oo-table");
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
      for (const c of cols) {
        const rawV = r[c.name];
        const mappedRef =
          !c.masked && refLabels[c.name] && rawV !== null && rawV !== undefined
            ? refLabels[c.name][String(rawV)]
            : null;
        const txt = mappedRef
          ? mappedRef
          : c.choice_labels && rawV !== null && rawV !== undefined && c.choice_labels[String(rawV)]
            ? String(c.choice_labels[String(rawV)])
            : ENUM_VALUE_FIELDS.has(c.name) && typeof rawV === "string"
              ? formatStatus(rawV, p.state_labels)
              : formatValue(rawV, c.name, c.label || "");
        const td = el("td", txt.length > 28 ? "oo-cell-wrap" : "");
        const pillCls = !mappedRef ? semanticPillClass(c.name, rawV) : "";
        if (pillCls) td.appendChild(el("span", pillCls, txt));
        else td.textContent = txt;
        if (txt.length > 28) td.title = txt;
        tr.appendChild(td);
      }
      tbody.appendChild(tr);
    }
    tbl.appendChild(tbody);
    const tblWrap = el("div", "oo-table-wrap");
    tblWrap.appendChild(tbl);
    body.appendChild(tblWrap);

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
    if (p.run_id) strip.appendChild(el("span", "oo-badge oo-badge-mask", `流水号：${p.run_id}`));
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
    const svcStateLabels = p.state_labels && typeof p.state_labels === "object" ? p.state_labels : null;
    const rlsLocks =
      card.actor && card.actor.rls_tags && typeof card.actor.rls_tags === "object" ? card.actor.rls_tags : {};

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
          mode: card.mode || "live",
        })
      );
      return;
    }

    const hasParams = p.params && Object.keys(p.params).length > 0;
    const hasSchemaProps =
      p.input_schema && p.input_schema.properties && Object.keys(p.input_schema.properties).length > 0;

    // On rejected cards, immediately show the editable form inline so users can fix & resubmit in 1 step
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
          mode: card.mode || "live",
        })
      );
      return;
    }

    if (hasParams) {
      body.appendChild(el("div", "oo-sec-title", "已填参数"));
      const grid = el("div", "oo-grid");
      const schemaProps = (p.input_schema && p.input_schema.properties) || {};
      for (const [k, v] of orderedParamEntries(p.params, p.input_schema)) {
        const kv = el("div", "oo-kv");
        const pDesc = (schemaProps[k] && (schemaProps[k].description || schemaProps[k].title)) || "";
        const kLbl = formatFieldLabel(k, pDesc);
        kv.appendChild(el("div", "oo-kv-k", kLbl));
        const chLbls = (schemaProps[k] && schemaProps[k]["x-oo-choice-labels"]) || svcStateLabels;
        const vTxt =
          chLbls && typeof v === "string" && chLbls[v]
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
            sessionId: sid, targetName, displayLabel, readonly: isReadonly, inputSchema: p.input_schema,
            initialParams: p.params || {}, lockedFields: rlsLocks, description: targetInfo.description || "",
            requiresConfirm: reqConfirm, mode: card.mode || "live",
            onClose: () => { isOpen = false; clearNode(editHost); },
          });
          editHost.appendChild(fEl);
          if (typeof fEl.scrollIntoView === "function") fEl.scrollIntoView({ behavior: "smooth", block: "nearest" });
        }
      });
      editBar.appendChild(editBtn);
      body.appendChild(editBar);
      body.appendChild(editHost);
    }

    if (p.return_value !== null && p.return_value !== undefined) {
      body.appendChild(el("div", "oo-sec-title", "执行结果"));
      if (
        Array.isArray(p.return_value) &&
        p.return_value.length > 0 &&
        p.return_value.every((it) => it && typeof it === "object" && !Array.isArray(it))
      ) {
        const keys = Array.from(
          new Set(p.return_value.flatMap((it) => Object.keys(it)))
        );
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
            const rv = row[k];
            const cellTxt =
              ENUM_VALUE_FIELDS.has(k) && typeof rv === "string"
                ? formatStatus(rv, svcStateLabels)
                : formatValue(rv, k, retFieldLabels[k] || "");
            tr.appendChild(el("td", "", cellTxt));
          }
          tbody.appendChild(tr);
        }
        tbl.appendChild(tbody);
        const wrapTbl = el("div", "oo-table-wrap");
        wrapTbl.appendChild(tbl);
        body.appendChild(wrapTbl);
      } else if (typeof p.return_value === "object" && !Array.isArray(p.return_value)) {
        const scalarEntries = [];
        const tableEntries = [];
        for (const [k, v] of Object.entries(p.return_value)) {
          if (
            Array.isArray(v) &&
            v.length > 0 &&
            v.every((it) => it && typeof it === "object" && !Array.isArray(it))
          ) {
            tableEntries.push([k, v]);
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
            const vTxt =
              ENUM_VALUE_FIELDS.has(k) && typeof v === "string"
                ? formatStatus(v, svcStateLabels)
                : formatValue(v, k, lbl);
            kv.appendChild(el("div", "oo-kv-v", vTxt));
            grid.appendChild(kv);
          }
          body.appendChild(grid);
        }
        for (const [tk, rows] of tableEntries) {
          const secLbl = retFieldLabels[tk] || formatFieldLabel(tk);
          body.appendChild(el("div", "oo-sec-title", `${secLbl}（${rows.length} 条）`));
          const cols = Array.from(new Set(rows.flatMap((it) => Object.keys(it))));
          const tbl = el("table", "oo-table");
          const thead = documentRef.createElement("thead");
          const trH = documentRef.createElement("tr");
          for (const ck of cols) {
            const cLbl = retFieldLabels[ck] || formatFieldLabel(ck);
            trH.appendChild(el("th", "", cLbl));
          }
          thead.appendChild(trH);
          tbl.appendChild(thead);
          const tbody = documentRef.createElement("tbody");
          for (const row of rows) {
            const tr = documentRef.createElement("tr");
            for (const ck of cols) {
              const rv = row[ck];
              const cLbl = retFieldLabels[ck] || formatFieldLabel(ck);
              const cellTxt =
                ENUM_VALUE_FIELDS.has(ck) && typeof rv === "string"
                  ? formatStatus(rv, svcStateLabels)
                  : formatValue(rv, ck, cLbl);
              tr.appendChild(el("td", "", cellTxt));
            }
            tbody.appendChild(tr);
          }
          tbl.appendChild(tbody);
          const wrapTbl = el("div", "oo-table-wrap");
          wrapTbl.appendChild(tbl);
          body.appendChild(wrapTbl);
        }
      } else {
        body.appendChild(el("div", "oo-kv", formatValue(p.return_value)));
      }
    }

    const stagedOutbox = Array.isArray(p.staged_outbox) ? p.staged_outbox : [];
    if (stagedOutbox.length > 0 && !isPublicSvcCard) {
      const isSandboxCommitted = card.mode === "sandbox" && phase === "committed";
      if (isSandboxCommitted) {
        body.appendChild(
          el(
            "div",
            "oo-banner",
            `🧪 沙盘演练模式：已自动熔断 ${stagedOutbox.length} 条外部系统写指令，未向真实外部系统写入任何单据。`
          )
        );
      }
      const obTitle =
        phase === "dry_run_preview"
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
        if (hasIdemHead) obHead.appendChild(el("span", "oo-badge", `幂等键：${ob.idempotency_key || ob.call_id}`));
        obBox.appendChild(obHead);
        if (ob.params && typeof ob.params === "object" && Object.keys(ob.params).length > 0) {
          const obParamLabels = ob.param_labels && typeof ob.param_labels === "object" ? ob.param_labels : {};
          const kv = el("div", "oo-kv");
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
                  return `${name} × ${q} @ ¥${up}${amt !== "" ? ` = ¥${amt}` : ""}`;
                }
                return Object.entries(ln).slice(0, 4).map(([lk, lv]) => `${formatFieldLabel(lk, obParamLabels[lk] || "")}:${lv}`).join(" ");
              });
              const more = pv.length > 5 ? ` 等共 ${pv.length} 行` : "";
              kv.appendChild(el("span", "oo-badge", `${pLbl}：${lineStrs.join("；")}${more}`));
            } else {
              kv.appendChild(el("span", "oo-badge", `${pLbl}：${formatValue(pv, pk, pLbl)}`));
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
        body.appendChild(
          el("div", "oo-kv", `${d.item_id} → 「${tgtDisp}」${stLabel}${resSuffix}`)
        );
      }
    }

    const diffs = Array.isArray(p.diffs) ? p.diffs : [];
    if (diffs.length > 0 && !isPublicSvcCard) {
      body.appendChild(el("div", "oo-sec-title", `数据变更对比（${diffs.length} 个对象）`));
      const tbl = el("table", "oo-table");
      const thead = documentRef.createElement("thead");
      const trH = documentRef.createElement("tr");
      for (const h of ["操作", "对象", "字段", "变更前 → 变更后"]) trH.appendChild(el("th", "", h));
      thead.appendChild(trH);
      tbl.appendChild(thead);
      const tbody = documentRef.createElement("tbody");
      for (const d of diffs) {
        const changes =
          Array.isArray(d.changes) && d.changes.length > 0
            ? d.changes
            : [{ field: "—", before: null, after: null, masked: false }];
        for (const ch of changes) {
          const tr = documentRef.createElement("tr");
          tr.appendChild(el("td", "", DIFF_OP_LABELS[d.op] || d.op || "修改"));
          const dispObjType = formatEntityLabel(d.entity_type, { [d.entity_type]: d.entity_label });
          tr.appendChild(el("td", "", `${dispObjType} · ${d.entity_id}`));
          const dispField = formatFieldLabel(ch.field, ch.label);
          const tdField = el("td", "", ch.masked ? `🔒 ${dispField}` : dispField);
          if (ch.field && dispField !== ch.field) tdField.title = ch.field;
          tr.appendChild(tdField);
          const tdVal = documentRef.createElement("td");
          const dStateLabels =
            d.state_labels && typeof d.state_labels === "object" && Object.keys(d.state_labels).length > 0
              ? d.state_labels
              : svcStateLabels;
          const dFieldChoices = d.choice_labels && d.choice_labels[ch.field] ? d.choice_labels[ch.field] : null;
          const fmtDiffVal = (raw) => {
            if (dFieldChoices && raw !== null && raw !== undefined && dFieldChoices[String(raw)]) {
              return String(dFieldChoices[String(raw)]);
            }
            if (ch.field === "status") return formatStatus(raw, dStateLabels);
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

  function renderCard(card) {
    const wrap = el("div", "oo-card-wrap" + (card.mode === "sandbox" ? " oo-sandbox" : ""));
    wrap.setAttribute("data-oo-card-type", card.card_type);
    wrap.setAttribute("data-oo-card-mode", card.mode || "live");

    const head = el("div", "oo-head");
    if (state.history.length > 0) {
      const backBtn = el("button", "oo-btn", "← 返回");
      backBtn.type = "button";
      backBtn.addEventListener("click", () => {
        state.currentCard = state.history.pop();
        state.banner = null;
        render();
      });
      head.appendChild(backBtn);
    }

    const isPublicCard = Boolean(card.actor && card.actor.role === "__public__");
    const actor = card.actor || {};
    const cardPayload = card.payload || {};
    const cardRoleLabels = cardPayload.role_labels && typeof cardPayload.role_labels === "object" ? cardPayload.role_labels : {};
    head.appendChild(
      el("span", `oo-badge oo-badge-${card.card_type}`, isPublicCard ? "自助服务" : CARD_TYPE_LABELS[card.card_type] || card.card_type)
    );
    head.appendChild(el("span", "oo-title", card.title || CARD_TYPE_LABELS[card.card_type] || "业务卡片"));
    if (!isPublicCard && actor.display_name) {
      head.appendChild(el("span", "oo-actor-chip", `👤 ${actor.display_name}`));
    }
    if (!isPublicCard) {
      head.appendChild(
        el(
          "span",
          card.mode === "sandbox" ? "oo-badge oo-badge-sandbox" : "oo-badge oo-badge-live",
          card.mode === "sandbox" ? "沙盘模式" : "正式库"
        )
      );
    }

    const btnJson = el("button", "oo-btn oo-btn-subtle", "原始数据");
    btnJson.type = "button";
    btnJson.title = "查看/隐藏原始结构化数据";
    if (!isPublicCard) head.appendChild(btnJson);
    wrap.appendChild(head);

    // Clickable Breadcrumbs when navigated deeper than home
    if (state.history.length > 0 && !isPublicCard) {
      const bc = el("div", "oo-breadcrumbs");
      state.history.forEach((hCard, idx) => {
        const shortT = (hCard.title || CARD_TYPE_LABELS[hCard.card_type] || "上级").replace(/\s*·\s*上岗工作台$/, "");
        const cBtn = el("button", "oo-crumb-btn", shortT);
        cBtn.type = "button";
        cBtn.addEventListener("click", () => {
          const target = state.history[idx];
          const isStale = (target._ooWriteGen ?? 0) < (state.writeGeneration || 0);
          state.history = state.history.slice(0, idx);
          state.banner = null;
          if (isStale && target.session_id) {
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
        });
        bc.appendChild(cBtn);
        bc.appendChild(el("span", "oo-crumb-sep", "›"));
      });
      bc.appendChild(el("span", "oo-crumb-cur", card.title || CARD_TYPE_LABELS[card.card_type] || "当前"));
      wrap.appendChild(bc);
    }

    const sub = el("div", "oo-subbar");
    const ontoDisp = cardPayload.ontology_label || card.ontology || "";
    const roleDisplay = formatRoleLabel(actor.role, cardRoleLabels) || formatActorRole(actor.role);
    sub.appendChild(el("span", "", roleDisplay ? `${ontoDisp} · ${roleDisplay}` : ontoDisp));
    if (actor.rls_tags && Object.keys(actor.rls_tags).length > 0) {
      const rlsText = Object.entries(actor.rls_tags)
        .map(([k, v]) => `${formatFieldLabel(k)}=${formatStatus(v)}`)
        .join("，");
      sub.appendChild(el("span", "oo-badge", `数据范围：${rlsText}`));
    }
    if (card.subtitle) {
      const dupMeta =
        (card.ontology &&
          card.subtitle.includes(card.ontology) &&
          (card.subtitle.includes("LIVE") || card.subtitle.includes("SANDBOX"))) ||
        (actor.display_name && (card.subtitle === `操作员：${actor.display_name}` || card.subtitle === `经办人：${actor.display_name}`));
      if (!dupMeta) sub.appendChild(el("span", "", formatSubtitle(card.subtitle, cardPayload.state_labels || null)));
    }
    if (card.session_id) {
      const isMailbox = card.card_type === "mailbox";
      const isRoleHome = card.card_type === "role";
      const wbBtn = el(
        "button",
        "oo-btn",
        isMailbox ? "↻ 刷新收件箱" : isRoleHome ? "↻ 刷新工作台" : "🏠 返回工作台"
      );
      wbBtn.type = "button";
      wbBtn.style.marginLeft = "auto";
      wbBtn.addEventListener("click", () => {
        if (!isMailbox && !isRoleHome) state.history = [];
        return isMailbox
          ? invokeServerTool("work_items", { session_id: card.session_id, op: "inbox" }, "正在刷新任务收件箱...")
          : invokeServerTool("get_role_handbook", { session_id: card.session_id }, "正在加载岗位工作台...");
      });
      sub.appendChild(wbBtn);
    }
    wrap.appendChild(sub);

    const body = el("div", "oo-body");
    const servicePhase = card.card_type === "service" && card.payload ? card.payload.phase : "";
    const isTopConfirm =
      (servicePhase === "dry_run_preview" || servicePhase === "committed") &&
      Array.isArray(card.interactions) &&
      card.interactions.length > 0;
    if (isTopConfirm) {
      const topBar = el("div", servicePhase === "committed" ? "oo-confirm-bar oo-confirm-ok" : "oo-confirm-bar");
      topBar.appendChild(
        el(
          "span",
          "oo-confirm-hint",
          servicePhase === "committed"
            ? "操作已提交生效，可直接进入关联单据继续下一步："
            : "变更预演通过，核对下方变更无误后请点击确认："
        )
      );
      const btnGroup = el("div", "oo-actions oo-actions-inline");
      for (const intent of card.interactions) {
        btnGroup.appendChild(renderWorkItemAction(intent, body));
      }
      topBar.appendChild(btnGroup);
      body.appendChild(topBar);
    }

    if (card.card_type === "role") renderRolePayload(body, card);
    else if (card.card_type === "mailbox") renderMailboxPayload(body, card);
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

    wrap.append(body, jsonPre);
    return wrap;
  }

  function render() {
    clearNode(root);
    const shell = el("div", "oo-shell");

    const isPublicActive = Boolean(
      state.currentCard && state.currentCard.actor && state.currentCard.actor.role === "__public__"
    );
    if (state.sessions.length > 0 && !isPublicActive && !state.hideSessionBar) {
      const swCbs = createSwitcherCallbacks({ state, bridge, extractToolPayload, invokeServerTool, render });
      shell.appendChild(renderIdentitySwitcher(el, clearNode, state, { formatActorRole, ...swCbs }));
    }

    dirtyGuardHost = el("div", "oo-dirty-guard-host");
    shell.appendChild(dirtyGuardHost);
    refreshDirtyGuardBar();
    bannerHost = el("div", "oo-banner-host");
    shell.appendChild(bannerHost);
    refreshBannerBar();

    if (state.currentCard) {
      shell.appendChild(renderCard(state.currentCard));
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

  return {
    state,
    render,
    pollFocus: () => focusSync.pollFocus(),
    startFocusPolling: (w, d, ms) => focusSync.startAutoPoll(w, d, ms),
    stopFocusPolling: () => focusSync.stopAutoPoll(),
    markFormDirty: (v) => { state.isFormDirty = Boolean(v); },
    setHostOptions: (opts) => { if (opts && typeof opts.hideSessionBar === "boolean") { state.hideSessionBar = opts.hideSessionBar; render(); } },
    setLoading(text) {
      state.loadingText = text || "正在加载...";
      render();
    },
    applyToolResult(toolResult) {
      const parsed = extractToolPayload(toolResult);
      state.loadingText = "";
      if (parsed.sessions) state.sessions = parsed.sessions;
      if (parsed.data && parsed.data.switcher_mode) state.switcherMode = parsed.data.switcher_mode;
      if (parsed.data && parsed.data.roster !== undefined) state.identityRoster = parsed.data.roster;
      if (parsed.card) {
        state.rawFallback = null;
        if (parsed.card.session_id) {
          const matchedS = state.sessions.find((s) => s.session_id === parsed.card.session_id);
          if (matchedS) recordRecentIdentity(state, matchedS);
        }
        focusSync.handleRemoteCard(parsed.card, parsed.data && parsed.data.focus_seq, { fromAgent: true });
        return;
      }
      if (parsed.error) {
        state.banner = { text: `操作未通过：${parsed.error.message}`, isError: true };
        render();
        return;
      }
      if (parsed.sessions) {
        state.currentCard = null;
        state.rawFallback = null;
        render();
        return;
      }
      if (parsed.data && Object.keys(parsed.data).length > 0) {
        state.rawFallback = parsed.data;
      }
      render();
    },
  };
}
