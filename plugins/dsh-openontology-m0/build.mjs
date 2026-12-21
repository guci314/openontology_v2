import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const sharedCssPath = path.resolve(__dirname, "../antigravity-openontology/ui/src/styles.css");
const outPath = path.resolve(__dirname, "lib/client.js");

const result = await Bun.build({
  entrypoints: [path.join(__dirname, "src/client.js")],
  bundle: true,
  format: "cjs",
  minify: false,
  target: "browser",
});

if (!result.success) {
  for (const log of result.logs) console.error(log);
  process.exit(1);
}

const cssCode = fs.readFileSync(sharedCssPath, "utf8");
const rawBundle = await result.outputs[0].text();
// Replace placeholder literal with JSON-escaped shared stylesheet text
const withCss = rawBundle.replace('"__OO_SHARED_CSS__"', () => JSON.stringify(cssCode));

const wrapped = `window.__ModuleLoader__.load({
  id: "dsh-openontology-m0",
  factory: (hostRequire) => {
    var module = { exports: {} };
    var exports = module.exports;
${withCss}
    const __raw = module.exports;
    return Object.assign({}, __raw, {
      apply: (ctx) => (typeof __raw.apply === "function" ? __raw.apply(ctx, hostRequire) : undefined),
    });
  }
});
`;

fs.mkdirSync(path.dirname(outPath), { recursive: true });
fs.writeFileSync(outPath, wrapped, "utf8");
console.log(`Built ${outPath} (${Buffer.byteLength(wrapped, "utf8")} bytes)`);
