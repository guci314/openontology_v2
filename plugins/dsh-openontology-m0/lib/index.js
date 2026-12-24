/**
 * dsh-openontology-m0 宿主半（Node / Cordis Service Bridge）.
 *
 * 1. 通过 `ctx.webServer` 注册 `/api/oo-m0/*` 直连路由，让 DSH 右侧边栏与行内卡片毫秒级直调
 *    `ctx.tools` 上挂载的 `mcp__oo-m0__*` 工具（零 LLM 中转、零 Token 消耗）；
 * 2. 通过 `/api/oo-m0/focus-context` + `ctx.systemPrompt.context(...)` 实现静默「右 → 左」焦点同步；
 * 3. 与 `plugins/antigravity-openontology/ui/src/renderer.js` 共享同一套四卡片引擎与双向焦点协议。
 *
 * @module dsh-openontology-m0
 */

import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const DEFAULT_APP_HTML_PATH = path.resolve(__dirname, "../../../openontology/mcp/assets/m0_cards_app.html");

export const ALLOWED_M0_TOOLS = new Set([
  "open_m0_workbench",
  "list_active_sessions",
  "get_workbench_focus",
  "open_session",
  "get_role_handbook",
  "query_objects",
  "invoke_action",
  "dry_run_action",
  "work_items",
  "call_readonly_service",
  "world_ops",
]);

export const name = "openontology-m0-bridge";

function sendJson(res, status, payload) {
  const body = Buffer.from(JSON.stringify(payload), "utf8");
  res.writeHead(status, {
    "Content-Type": "application/json; charset=utf-8",
    "Content-Length": String(body.length),
    "Cache-Control": "no-store",
  });
  res.end(body);
}

function readJsonBody(req, maxBytes = 1024 * 1024) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let total = 0;
    req.on("data", (chunk) => {
      total += chunk.length;
      if (total > maxBytes) {
        reject(new Error("Request body too large"));
        req.destroy();
        return;
      }
      chunks.push(chunk);
    });
    req.on("end", () => {
      try {
        const raw = Buffer.concat(chunks).toString("utf8").trim();
        resolve(raw ? JSON.parse(raw) : {});
      } catch (err) {
        reject(new Error(`Invalid JSON body: ${err.message}`));
      }
    });
    req.on("error", reject);
  });
}

export const ALLOWED_M0_PREFIXES = Object.freeze([
  "mcp__oo-m0__",
  "mcp__openontology_m0__",
  "mcp__openontology-m0__",
]);

const UI_ORIGIN_TOOLS = new Set([
  "open_session",
  "get_role_handbook",
  "query_objects",
  "invoke_action",
  "dry_run_action",
  "work_items",
  "call_readonly_service",
  "world_ops",
]);

export function resolveM0ToolName(toolsService, rawToolName, { allowedPrefixes = ALLOWED_M0_PREFIXES } = {}) {
  if (!toolsService || typeof rawToolName !== "string" || !ALLOWED_M0_TOOLS.has(rawToolName)) return null;
  const prefixes = Array.isArray(allowedPrefixes) && allowedPrefixes.length > 0 ? allowedPrefixes : ALLOWED_M0_PREFIXES;
  const candidates = prefixes.map((p) => `${p}${rawToolName}`);
  if (typeof toolsService.get === "function") {
    for (const candidate of candidates) {
      if (toolsService.get(candidate)) return candidate;
    }
  }
  if (typeof toolsService.schemas === "function") {
    const schemas = toolsService.schemas() || [];
    const allowedSet = new Set(candidates);
    for (const sc of schemas) {
      if (sc && typeof sc.name === "string" && allowedSet.has(sc.name)) {
        return sc.name;
      }
    }
  }
  return null;
}

function parseJsonFromContentBlocks(blocks) {
  if (!Array.isArray(blocks)) return null;
  for (const block of blocks) {
    if (block && block.type === "text" && typeof block.text === "string") {
      try {
        const parsed = JSON.parse(block.text);
        if (parsed && typeof parsed === "object") return parsed;
      } catch {
        // ignore non-JSON text blocks
      }
    }
  }
  return null;
}

export function normalizeToolExecutionResult(execResult) {
  if (!execResult || typeof execResult !== "object") {
    return { isError: true, content: [{ type: "text", text: JSON.stringify({ ok: false, error: "EMPTY_RESULT", message: "Empty tool result" }) }] };
  }
  if (execResult.isError) {
    const rawMsg = (execResult.error && execResult.error.message) || "";
    const parsedFromContent = parseJsonFromContentBlocks(execResult.content);
    let parsedFromMsg = null;
    if (!parsedFromContent && rawMsg.trim().startsWith("{")) {
      try {
        const obj = JSON.parse(rawMsg);
        if (obj && typeof obj === "object") parsedFromMsg = obj;
      } catch {
        // ignore non-JSON error text
      }
    }
    const structuredErr = parsedFromContent || parsedFromMsg;
    if (structuredErr) {
      return {
        isError: true,
        structuredContent: structuredErr,
        content: [{ type: "text", text: JSON.stringify(structuredErr) }],
      };
    }
    const msg =
      rawMsg ||
      (Array.isArray(execResult.content) && execResult.content.map((c) => c && c.text).filter(Boolean).join(" ")) ||
      "Tool execution failed";
    return {
      isError: true,
      content: [{ type: "text", text: JSON.stringify({ ok: false, error: "TOOL_ERROR", message: msg }) }],
    };
  }
  let structured = null;
  const val = execResult.value;
  if (val && typeof val === "object") {
    // DSH mcp-client wraps upstream MCP CallToolResult inside execResult.value:
    // { content: [{ type: "text", text: "{\"ok\":true,\"data\":{\"card\":...}}" }], structuredContent?: ... }
    if (val.structuredContent && typeof val.structuredContent === "object") {
      structured = val.structuredContent;
    } else if (Array.isArray(val.content)) {
      structured = parseJsonFromContentBlocks(val.content);
    } else {
      structured = val;
    }
  }
  if (!structured) {
    structured = parseJsonFromContentBlocks(execResult.content);
  }
  const content =
    Array.isArray(val && val.content) && val.content.length > 0
      ? val.content
      : Array.isArray(execResult.content) && execResult.content.length > 0
        ? execResult.content
        : [{ type: "text", text: JSON.stringify(structured ?? {}) }];
  const out = { isError: Boolean(val && val.isError), content };
  if (structured && typeof structured === "object") {
    out.structuredContent = structured;
  }
  return out;
}

function isSameOriginHeader(req) {
  const origin = req && req.headers ? String(req.headers.origin || "").trim() : "";
  if (!origin) return true;
  const host = req && req.headers ? String(req.headers.host || "").trim().toLowerCase() : "";
  if (!host) return false;
  try {
    const parsed = new URL(origin);
    return parsed.host.toLowerCase() === host && (parsed.protocol === "http:" || parsed.protocol === "https:");
  } catch {
    return false;
  }
}

function isStrictJsonContentType(req) {
  const raw = req && req.headers ? String(req.headers["content-type"] || "") : "";
  const media = raw.split(";", 1)[0].trim().toLowerCase();
  return media === "application/json";
}

function timingSafeTokenMatch(expected, supplied) {
  if (!expected || !supplied) return false;
  const a = Buffer.from(String(expected), "utf8");
  const b = Buffer.from(String(supplied), "utf8");
  if (a.length !== b.length) return false;
  return crypto.timingSafeEqual(a, b);
}

export function createM0BridgeHandlers({ tools, appHtmlPath = DEFAULT_APP_HTML_PATH, bridgeToken = null, allowedPrefixes = ALLOWED_M0_PREFIXES } = {}) {
  const authToken = String(bridgeToken || crypto.randomBytes(24).toString("hex"));
  const focusBySession = new Map();
  let lastActiveFocusKey = "";
  let latestFocusAt = 0;

  function _setSessionFocus(sessionKey, txt) {
    const key = String(sessionKey || "default").trim().slice(0, 128) || "default";
    const clean = String(txt || "").trim().slice(0, 4000);
    const now = Date.now();
    focusBySession.set(key, { text: clean, updatedAt: now });
    lastActiveFocusKey = key;
    latestFocusAt = now;
    if (focusBySession.size > 32) {
      const oldestKey = focusBySession.keys().next().value;
      if (oldestKey !== undefined && oldestKey !== key) focusBySession.delete(oldestKey);
    }
    return { key, length: clean.length, updatedAt: now };
  }

  function _getSessionFocus(sessionKey) {
    if (sessionKey && focusBySession.has(String(sessionKey))) {
      return focusBySession.get(String(sessionKey)).text || "";
    }
    if (lastActiveFocusKey && focusBySession.has(lastActiveFocusKey)) {
      return focusBySession.get(lastActiveFocusKey).text || "";
    }
    return "";
  }

  function listConnectedM0Tools() {
    const found = [];
    for (const raw of ALLOWED_M0_TOOLS) {
      const pub = resolveM0ToolName(tools, raw, { allowedPrefixes });
      if (pub) found.push({ raw, public: pub });
    }
    return found;
  }

  function verifyPostSecurity(req, res) {
    if (!isSameOriginHeader(req)) {
      sendJson(res, 403, { ok: false, error: "FORBIDDEN_ORIGIN", message: "Cross-origin request rejected" });
      return false;
    }
    if (!isStrictJsonContentType(req)) {
      sendJson(res, 415, { ok: false, error: "UNSUPPORTED_MEDIA_TYPE", message: "Content-Type must be application/json" });
      return false;
    }
    const supplied = req && req.headers ? String(req.headers["x-oo-m0-token"] || "") : "";
    if (!timingSafeTokenMatch(authToken, supplied)) {
      sendJson(res, 403, { ok: false, error: "INVALID_BRIDGE_TOKEN", message: "Missing or invalid X-OO-M0-Token" });
      return false;
    }
    return true;
  }

  async function handleRequest(req, res) {
    const method = (req.method || "GET").toUpperCase();
    const urlObj = new URL(req.url || "/", "http://127.0.0.1");
    const pathname = urlObj.pathname;

    if (method === "GET" && pathname === "/api/oo-m0/health") {
      if (!isSameOriginHeader(req)) {
        sendJson(res, 403, { ok: false, error: "FORBIDDEN_ORIGIN", message: "Cross-origin health check rejected" });
        return;
      }
      const connectedTools = listConnectedM0Tools();
      sendJson(res, 200, {
        ok: true,
        connected: connectedTools.length > 0,
        tools: connectedTools,
        bridgeToken: authToken,
        hasFocusContext: focusBySession.size > 0,
        focusSessionCount: focusBySession.size,
        focusUpdatedAt: latestFocusAt || null,
      });
      return;
    }

    if (method === "GET" && pathname === "/api/oo-m0/app.html") {
      try {
        const html = fs.readFileSync(appHtmlPath, "utf8");
        const buf = Buffer.from(html, "utf8");
        res.writeHead(200, {
          "Content-Type": "text/html; charset=utf-8",
          "Content-Length": String(buf.length),
          "Cache-Control": "no-store",
        });
        res.end(buf);
      } catch (err) {
        sendJson(res, 404, { ok: false, error: "APP_HTML_NOT_FOUND", message: String(err.message || err) });
      }
      return;
    }

    if (method === "POST" && pathname === "/api/oo-m0/focus-context") {
      if (!verifyPostSecurity(req, res)) return;
      try {
        const body = await readJsonBody(req, 64 * 1024);
        const rawText = typeof body.text === "string" ? body.text.trim() : "";
        const sKey = body.clientId || body.sessionId || "default";
        const info = _setSessionFocus(sKey, rawText);
        sendJson(res, 200, { ok: true, sessionKey: info.key, length: info.length, updatedAt: info.updatedAt });
      } catch (err) {
        sendJson(res, 400, { ok: false, error: "BAD_REQUEST", message: String(err.message || err) });
      }
      return;
    }

    if (method === "POST" && pathname === "/api/oo-m0/call-tool") {
      if (!verifyPostSecurity(req, res)) return;
      try {
        const body = await readJsonBody(req, 1024 * 1024);
        const rawName = String(body.name || "").trim();
        const toolArgs = body.arguments && typeof body.arguments === "object" ? { ...body.arguments } : {};
        if (!ALLOWED_M0_TOOLS.has(rawName)) {
          sendJson(res, 403, {
            ok: false,
            error: "TOOL_FORBIDDEN",
            message: `Tool ${rawName || "(empty)"} is not in the OpenOntology M0 allowlist`,
          });
          return;
        }
        if (UI_ORIGIN_TOOLS.has(rawName) && toolArgs.ui_initiated === undefined) {
          toolArgs.ui_initiated = true;
        }
        if (!tools || typeof tools.execute !== "function") {
          sendJson(res, 503, {
            ok: false,
            error: "TOOLS_UNAVAILABLE",
            message: "DSH ToolRuntime is not available on host context",
          });
          return;
        }
        const publicName = resolveM0ToolName(tools, rawName, { allowedPrefixes });
        if (!publicName) {
          sendJson(res, 503, {
            ok: false,
            error: "M0_SERVER_NOT_CONNECTED",
            message: `OpenOntology M0 MCP tool '${rawName}' is not registered (check mcp-oo-m0 config)`,
          });
          return;
        }
        const abortCtrl = new AbortController();
        const timer = setTimeout(() => abortCtrl.abort(), 90000);
        try {
          const execRes = await tools.execute({
            callId: `oo_ui_${crypto.randomBytes(6).toString("hex")}`,
            name: publicName,
            arguments: toolArgs,
            signal: abortCtrl.signal,
          });
          const normalized = normalizeToolExecutionResult(execRes);
          sendJson(res, 200, { ok: true, result: normalized });
        } finally {
          clearTimeout(timer);
        }
      } catch (err) {
        sendJson(res, 500, { ok: false, error: "BRIDGE_ERROR", message: String(err.message || err) });
      }
      return;
    }

    sendJson(res, 404, { ok: false, error: "NOT_FOUND", message: `Unknown route ${method} ${pathname}` });
  }

  return {
    handleRequest,
    bridgeToken: authToken,
    getFocusContext: (sessionKey) => _getSessionFocus(sessionKey),
    setFocusContext: (txt, sessionKey = "default") => _setSessionFocus(sessionKey, txt),
  };
}

export function apply(ctx) {
  if (!ctx || typeof ctx.inject !== "function") return;
  let sharedBridge = null;

  ctx.inject(["webServer", "tools"], (scope) => {
    const bridge = createM0BridgeHandlers({ tools: scope.tools });
    sharedBridge = bridge;
    if (scope.webServer && typeof scope.webServer.register === "function") {
      scope.effect(
        () =>
          scope.webServer.register({
            kind: "prefix",
            path: "/api/oo-m0",
            handler: (req, res) => bridge.handleRequest(req, res),
          }),
        "openontology-m0-bridge.routes"
      );
    }
    scope.inject(["systemPrompt"], (promptScope) => {
      if (promptScope.systemPrompt && typeof promptScope.systemPrompt.context === "function") {
        promptScope.effect(
          () =>
            promptScope.systemPrompt.context({
              name: "openontology-workbench-focus",
              order: 90,
              required: true,
              interpolate: false,
              text: (promptCtx) => {
                if (!sharedBridge) return "";
                const sKey =
                  (promptCtx && (promptCtx.sessionId || promptCtx.conversationId || promptCtx.clientId)) || undefined;
                return sharedBridge.getFocusContext(sKey);
              },
            }),
          "openontology-m0-bridge.focus-context"
        );
      }
    });
  });
}
