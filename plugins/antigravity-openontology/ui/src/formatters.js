/**
 * Pure formatting, schema-resolution, and payload extraction helpers for OpenOntology M0 Cards.
 *
 * Extracted from ``renderer.js`` to keep the controller lean and well under Gate 5 ceilings.
 */

export const CARD_SCHEMA = "oo.card/v1";

export const CARD_TYPE_LABELS = {
  role: "岗位工作台",
  entity: "业务单据",
  service: "业务办理",
  mailbox: "任务收件箱",
};

export const PHASE_LABELS = {
  readonly_result: "查询结果",
  form: "信息填写",
  dry_run_preview: "确认前核对",
  committed: "已提交生效",
  rejected: "校验未通过",
};

// Universal framework & WorkItem states only (domain states come from M1 state_labels / choice_labels)
export const STATUS_LABELS = {
  OPEN: "待处理",
  IN_PROGRESS: "处理中",
  COMPLETED: "已完成",
  REJECTED: "已退回",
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
  WorkItemGroup: "汇合栅栏",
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

export function filterRedundantAliasColumns(cols, rows) {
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

export const ENUM_VALUE_FIELDS = new Set([
  "status",
  "priority",
  "org",
  "decision",
]);

export const LONG_TEXT_FIELD_RE = /(description|note|notes|remark|reason|resolution|summary|comment|detail|content)/i;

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

export const CURRENCY_SYMBOLS = { CNY: "¥", RMB: "¥", USD: "$", EUR: "€", HKD: "HK$", GBP: "£", JPY: "¥" };
export const ISO_TS_RE = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})(?::\d{2}(?:\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?$/;
export const DECIMAL_STR_RE = /^-?(?:0|[1-9]\d*)(?:\.\d+)?$/;
export const MONEY_FIELD_RE = /(?:amount|price|credit|balance|limit|fee|cost|paid|allocated|subtotal|revenue|tariff|refund|budget|debit|quota|cap|committed|spent|remaining|available|payable|receivable|total_amount|total_price|total_value|tax_amount|net_amount|gross_amount)/i;
export const COUNT_FIELD_RE = /(?:qty|quantity|count|seats|calls|days|weight|hours|attempts|retries|lines|bonds)/i;
export const YEAR_FIELD_RE = /^(?:year|fiscal_year|tax_year|budget_year|年份|年度|财年|会计年度|所属年度)$|_year$/i;
export const RATE_FIELD_RE = /(?:^rate$|_rate$|^ratio$|税率|比率|利率|折扣率)/i;
export const CODE_OR_ID_FIELD_RE = /(?:^id$|_id$|^code$|_code$|^no$|_no$|account|phone|mobile|iban|card|zip|postal)/i;

export function resolveCurrencySymbol(code) {
  const k = String(code || "").trim().toUpperCase();
  if (!k) return "¥";
  return CURRENCY_SYMBOLS[k] || `${k} `;
}

export function formatDecimalString(rawStr, forceDecimals = false) {
  const s = String(rawStr ?? "").trim();
  if (!DECIMAL_STR_RE.test(s)) return s;
  const neg = s.startsWith("-");
  const body = neg ? s.slice(1) : s;
  const dotIdx = body.indexOf(".");
  const intPart = dotIdx >= 0 ? body.slice(0, dotIdx) : body;
  let decPart = dotIdx >= 0 ? body.slice(dotIdx + 1) : "";
  if (forceDecimals) {
    if (decPart.length === 0) decPart = "00";
    else if (decPart.length === 1) decPart = `${decPart}0`;
  }
  const withCommas = intPart.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  const signed = neg ? `-${withCommas}` : withCommas;
  return decPart.length > 0 ? `${signed}.${decPart}` : signed;
}

export function formatNumberWithCommas(num, forceDecimals = false) {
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

export function _parseScaledDecimal(raw, scale = 4) {
  const s = String(raw ?? "").trim();
  if (!DECIMAL_STR_RE.test(s)) return null;
  const neg = s.startsWith("-");
  const body = neg ? s.slice(1) : s;
  const [intP, decP = ""] = body.split(".");
  const padded = (decP + "0".repeat(scale)).slice(0, scale);
  const big = BigInt(intP) * BigInt(10 ** scale) + BigInt(padded);
  return neg ? -big : big;
}

export function _formatScaledDecimal(bigVal, scale = 4) {
  const neg = bigVal < 0n;
  const abs = neg ? -bigVal : bigVal;
  const roundFactor = BigInt(10 ** Math.max(0, scale - 2));
  const cents = (abs + roundFactor / 2n) / roundFactor;
  const cInt = cents / 100n;
  const cFrac = String(cents % 100n).padStart(2, "0");
  const str = `${neg ? "-" : ""}${cInt}.${cFrac}`;
  return formatDecimalString(str, true);
}

export function formatValue(val, fieldName = "", fieldLabel = "") {
  if (val === null || val === undefined) return "—";
  if (val === "") return "—";
  if (typeof val === "boolean") return val ? "是" : "否";
  const fnStr = String(fieldName || "");
  const flStr = String(fieldLabel || "");
  const isMoneyField = MONEY_FIELD_RE.test(fnStr) && !COUNT_FIELD_RE.test(fnStr) && !RATE_FIELD_RE.test(fnStr);
  const isYearField = !isMoneyField && (YEAR_FIELD_RE.test(fnStr.trim()) || YEAR_FIELD_RE.test(flStr.trim()));
  if (typeof val === "number") {
    if (isMoneyField) return formatNumberWithCommas(val, true);
    if (isYearField) return String(val);
    if (Math.abs(val) >= 1000) return formatNumberWithCommas(val, false);
    return String(val);
  }
  if (typeof val === "string") {
    const trimmed = val.trim();
    const tsFmt = formatIsoTimestampLocal(trimmed);
    if (tsFmt) return tsFmt;
    if (DECIMAL_STR_RE.test(trimmed) && !CODE_OR_ID_FIELD_RE.test(fnStr)) {
      if (isMoneyField) return formatDecimalString(trimmed, true);
      if (isYearField) return trimmed;
      if (trimmed.includes(".")) {
        return RATE_FIELD_RE.test(fnStr) ? trimmed : formatDecimalString(trimmed, true);
      }
    }
    return val;
  }
  if (typeof val === "object" && !Array.isArray(val)) {
    if (typeof val.attachment_id === "string" && val.attachment_id && typeof val.filename === "string") {
      return `📎 ${val.filename}`;
    }
    if ((typeof val.amount === "number" || typeof val.amount === "string") && typeof val.currency === "string") {
      const sym = resolveCurrencySymbol(val.currency);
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

export function isHiddenNoiseField(name, val) {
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
  const targetName =
    p.target && p.target.name
      ? formatActionLabel(p.target.name, p.target.description || "")
      : card.title || "当前操作";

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

export function splitServiceTarget(targetName) {
  const s = String(targetName || "");
  const dot = s.indexOf(".");
  if (dot > 0 && dot < s.length - 1) {
    return { service: s.slice(0, dot), operation: s.slice(dot + 1) };
  }
  return { service: s, operation: s };
}

const ENTITY_KIND_ORDER = { document: 0, ledger: 1, master: 2 };
const ENTITY_KIND_GROUP_LABELS = {
  document: "📄 业务单据",
  ledger: "📊 台账余额",
  master: "🗂 基础档案",
  other: "📋 协作待办与其他",
};

export function entityKindIcon(kind) {
  if (kind === "document") return "📄";
  if (kind === "ledger") return "📊";
  if (kind === "master") return "🗂";
  return "📋";
}

export function groupEntitiesForRoleNav(entities, entityKinds, entityModules, moduleLabels, entityCounts) {
  const kinds = entityKinds && typeof entityKinds === "object" ? entityKinds : {};
  const mods = entityModules && typeof entityModules === "object" ? entityModules : {};
  const modLabels = moduleLabels && typeof moduleLabels === "object" ? moduleLabels : {};
  const counts = entityCounts && typeof entityCounts === "object" ? entityCounts : {};

  const sortList = (list) =>
    [...list].sort((a, b) => {
      const aWi = a === "WorkItem" ? 1 : 0;
      const bWi = b === "WorkItem" ? 1 : 0;
      if (aWi !== bWi) return aWi - bWi;
      const ka = kinds[a] in ENTITY_KIND_ORDER ? ENTITY_KIND_ORDER[kinds[a]] : 3;
      const kb = kinds[b] in ENTITY_KIND_ORDER ? ENTITY_KIND_ORDER[kinds[b]] : 3;
      if (ka !== kb) return ka - kb;
      const ca = typeof counts[a] === "number" ? counts[a] : -1;
      const cb = typeof counts[b] === "number" ? counts[b] : -1;
      if (ca !== cb) return cb - ca;
      return a.localeCompare(b);
    });

  const sorted = sortList(entities);
  const distinctMods = [...new Set(sorted.map((e) => mods[e]).filter(Boolean))];
  if (distinctMods.length >= 2 && sorted.length > 6) {
    const groups = [];
    const byMod = new Map();
    const unassigned = [];
    for (const e of sorted) {
      const m = mods[e];
      if (m) {
        if (!byMod.has(m)) byMod.set(m, []);
        byMod.get(m).push(e);
      } else {
        unassigned.push(e);
      }
    }
    const modOrder = [];
    for (const e of entities) {
      const m = mods[e];
      if (m && byMod.has(m) && !modOrder.includes(m)) modOrder.push(m);
    }
    for (const m of Object.keys(modLabels)) {
      if (byMod.has(m) && !modOrder.includes(m)) modOrder.push(m);
    }
    for (const m of byMod.keys()) {
      if (!modOrder.includes(m)) modOrder.push(m);
    }
    for (let idx = 0; idx < modOrder.length; idx += 1) {
      const m = modOrder[idx];
      const items = sortList(byMod.get(m));
      const allMaster = items.every((e) => kinds[e] === "master");
      groups.push({
        key: `mod:${m}`,
        label: `📦 ${modLabels[m] || m}`,
        items,
        defaultCollapsed: allMaster && modOrder.length >= 3,
      });
    }
    if (unassigned.length > 0) {
      groups.push({
        key: "mod:__other__",
        label: "📋 通用与协作",
        items: sortList(unassigned),
        defaultCollapsed: true,
      });
    }
    return { grouped: true, groups, flat: sorted };
  }

  const distinctKinds = [...new Set(sorted.map((e) => kinds[e] || "other"))];
  if (distinctKinds.length >= 2 && sorted.length > 8) {
    const groups = [];
    for (const k of ["document", "ledger", "master", "other"]) {
      const items = sorted.filter((e) => (kinds[e] || "other") === k);
      if (items.length > 0) {
        groups.push({
          key: `kind:${k}`,
          label: ENTITY_KIND_GROUP_LABELS[k] || ENTITY_KIND_GROUP_LABELS.other,
          items,
          defaultCollapsed: k === "master" || k === "other",
        });
      }
    }
    return { grouped: true, groups, flat: sorted };
  }

  return { grouped: false, groups: [], flat: sorted };
}
