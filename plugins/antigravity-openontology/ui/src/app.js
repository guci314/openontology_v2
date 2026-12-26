import {
  App,
  applyDocumentTheme,
  applyHostStyleVariables,
} from "@modelcontextprotocol/ext-apps/app-with-deps";
import { createM0CardController } from "./renderer.js";

async function boot() {
  const root = document.getElementById("app");
  const app = new App({ name: "OpenOntology M0 Cards", version: "0.4.0" }, {});

  const bridge = {
    callServerTool: ({ name, arguments: args }) =>
      app.callServerTool({ name, arguments: args || {} }),
    canSendMessage: () => Boolean(app.getHostCapabilities()?.message),
    sendMessage: (text) =>
      app.sendMessage({
        role: "user",
        content: [{ type: "text", text }],
      }),
    updateModelContext: (text) =>
      typeof app.updateModelContext === "function"
        ? app.updateModelContext({ content: [{ type: "text", text }] })
        : Promise.resolve(),
  };

  const controller = createM0CardController({ root, doc: document, bridge });

  // Register handlers BEFORE connect() so no initial notification is missed.
  app.ontoolinput = () => {
    controller.setLoading("正在加载业务卡片...");
  };

  app.ontoolresult = (result) => {
    controller.applyToolResult(result);
  };

  app.ontoolcancelled = () => {
    controller.setLoading("");
  };

  app.onhostcontextchanged = (ctx) => {
    if (ctx?.theme) applyDocumentTheme(ctx.theme);
    if (ctx?.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
    if (ctx && (typeof ctx.hideSessionBar === "boolean" || typeof ctx.showDebugTools === "boolean")) {
      controller.setHostOptions({
        ...(typeof ctx.hideSessionBar === "boolean" ? { hideSessionBar: ctx.hideSessionBar } : {}),
        ...(typeof ctx.showDebugTools === "boolean" ? { showDebugTools: ctx.showDebugTools } : {}),
      });
    }
  };

  controller.render();

  await app.connect();
  const ctx = app.getHostContext();
  if (ctx?.theme) applyDocumentTheme(ctx.theme);
  if (ctx?.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
  if (ctx && (typeof ctx.hideSessionBar === "boolean" || typeof ctx.showDebugTools === "boolean")) {
    controller.setHostOptions({
      ...(typeof ctx.hideSessionBar === "boolean" ? { hideSessionBar: ctx.hideSessionBar } : {}),
      ...(typeof ctx.showDebugTools === "boolean" ? { showDebugTools: ctx.showDebugTools } : {}),
    });
  }
  controller.startFocusPolling(window, document, 2500);
}

boot().catch((err) => {
  const root = document.getElementById("app");
  if (root) {
    root.textContent = `OpenOntology M0 App 初始化失败：${err?.message || String(err)}`;
  }
});
