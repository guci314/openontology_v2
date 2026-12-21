import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const outPath = path.resolve(__dirname, "../../../openontology/mcp/assets/m0_cards_app.html");

const result = await Bun.build({
  entrypoints: [path.join(__dirname, "src/app.js")],
  bundle: true,
  format: "iife",
  minify: true,
  target: "browser",
});

if (!result.success) {
  for (const log of result.logs) console.error(log);
  process.exit(1);
}

const rawJs = await result.outputs[0].text();
const jsCode = rawJs.replace(/<\/script>/gi, "<\\/script>");
const cssCode = fs.readFileSync(path.join(__dirname, "src/styles.css"), "utf8");

const html = `<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>OpenOntology M0 Cards</title>
<style>
${cssCode}
</style>
</head>
<body>
<div id="app"></div>
<script>
${jsCode}
</script>
</body>
</html>
`;

fs.mkdirSync(path.dirname(outPath), { recursive: true });
fs.writeFileSync(outPath, html, "utf8");
console.log(`Built ${outPath} (${Buffer.byteLength(html, "utf8")} bytes)`);
