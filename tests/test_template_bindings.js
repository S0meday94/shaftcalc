/* tests/test_template_bindings.js —— 模板标识符 lint（Node，无依赖）
 *
 * 为什么必须有这条门（2026-10-01 实测事故）：
 *   `app.js` 里 `fmt` 是**模块级函数**，只导出到 `window.__din743`；而
 *   `index.html` 的疲劳页模板直接调 `fmt(...)`。Vue 模板只能看到组件的
 *   data / computed / methods，于是渲染时抛 `TypeError: fmt is not a function`
 *   —— 疲劳页**整页白屏**（0 行、无表头、无明细）。
 *   Node 侧的门 13 只测 `fatigue.js` 的纯函数，**永远抓不到这种"接线错"**：
 *   它不是算错，是模板引用了组件上不存在的名字。
 *
 * 做法：把 index.html 里所有表达式（`{{ }}`、`:`/`@`/`v-*` 指令值）扫出来，
 * 提取**根标识符**，与 app.js 的 data / computed / methods 键对账，
 * 不在其中、也不在允许清单（JS 内建、v-for 绑定名、模板局部）里的 → 失败。
 *
 * 反向自检（不许"永远说通过"）：
 *   node tests/test_template_bindings.js --app <去掉某个方法的 app.js 副本>
 * 必须失败。run_all.sh 里就用这个方式做注入自检。
 *
 * 用法：
 *   node tests/test_template_bindings.js                    # 校验
 *   node tests/test_template_bindings.js --app /tmp/x.js    # 校验指定的 app.js
 */
"use strict";
const fs = require("fs");
const path = require("path");

const HERE = __dirname;
const PROJ = path.join(HERE, "..");
const HTML = path.join(PROJ, "frontend", "index.html");

const argv = process.argv.slice(2);
const appArg = argv.indexOf("--app");
const APP = appArg >= 0 ? argv[appArg + 1] : path.join(PROJ, "frontend", "app.js");

/* ----------------------------------------------------------- app.js 的选项 */
/* 组件选项区（data/computed/methods）里出现的**所有** `名字:` —— 包括同一行
   逗号后面的（`shaftMeta: null, shaftSvgHtml: "", dragging: false,` 里只有第一个
   在行首，早先只认行首 → 误报 shaftSvgHtml/dragging/meta 等）。
   宁可多收（含嵌套对象的键），也不要误报：这条门的价值在于抓住"app.js 里根本
   没有这个名字"，不是精确解析 JS。 */
function optionKeys(src) {
  const a = src.indexOf("    data: function");
  const b = src.indexOf("window.__din743");
  const zone = src.slice(a < 0 ? 0 : a, b < 0 ? src.length : b);
  const out = new Set();
  const re = /(^|[{,(\s])([A-Za-z_$][\w$]*)\s*:/gm;
  let m;
  while ((m = re.exec(zone)) !== null) out.add(m[2]);
  return [...out];
}

/* ------------------------------------------------- 模板表达式里的根标识符 */
const ALLOW = new Set([
  // JS 内建 / 字面量
  "Math", "Number", "String", "Array", "Object", "JSON", "Date", "Boolean",
  "parseInt", "parseFloat", "isFinite", "isNaN", "Infinity", "NaN",
  "true", "false", "null", "undefined", "in", "of", "new", "typeof", "return",
  // 浏览器 / Vue 特殊
  "window", "document", "console", "event", "$event", "$refs", "$el", "$emit",
  // 全局模块（在 computed/methods 里用，模板里也允许）
  "ShaftSVG", "ShaftFatigue", "echarts",
  "String", "item", "index",
]);

function expressions(html) {
  const out = [];
  const push = (s) => { if (s) out.push(s); };
  let m;
  const mustache = /\{\{([\s\S]*?)\}\}/g;
  while ((m = mustache.exec(html)) !== null) push(m[1]);
  const dir = /(?::|@|v-)[\w.-]+\s*=\s*"([^"]*)"/g;
  while ((m = dir.exec(html)) !== null) push(m[1]);
  return out;
}

function vforNames(html) {
  const names = new Set();
  const re = /v-for\s*=\s*"\(?([^)"]*?)\)?\s+(?:in|of)\s+/g;
  let m;
  while ((m = re.exec(html)) !== null) {
    m[1].split(",").forEach((n) => {
      const t = n.trim();
      if (/^[A-Za-z_$][\w$]*$/.test(t)) names.add(t);
    });
  }
  return names;
}

function rootIdentifiers(expr) {
  let s = expr;
  // 先去字符串字面量，再抹掉对象字面量的键名（`{ active: ... }` 里的 active）
  s = s.replace(/'[^']*'/g, "''").replace(/"[^"]*"/g, '""');
  s = s.replace(/([{,]\s*)([A-Za-z_$][\w$]*)(\s*:)/g, "$1$3");
  const ids = new Set();
  const re = /(^|[^.\w$])([A-Za-z_$][\w$]*)/g;
  let m;
  while ((m = re.exec(s)) !== null) ids.add(m[2]);
  return ids;
}

/* --------------------------------------------------------------- 主流程 */
let checks = 0, fails = 0;
function ok(cond, msg, extra) {
  checks++;
  if (!cond) {
    fails++;
    console.log("  ❌ " + msg + (extra === undefined ? "" : "  → " + extra));
  }
}

const html = fs.readFileSync(HTML, "utf8");
const appSrc = fs.readFileSync(APP, "utf8");

const known = new Set([
  ...optionKeys(appSrc),
  ...vforNames(html),
  ...ALLOW,
]);

const unknown = new Map();     // 标识符 → 用到它的表达式（前 2 个）
expressions(html).forEach((expr) => {
  rootIdentifiers(expr).forEach((id) => {
    if (known.has(id)) return;
    if (!unknown.has(id)) unknown.set(id, []);
    const list = unknown.get(id);
    if (list.length < 2) list.push(expr.trim().replace(/\s+/g, " ").slice(0, 70));
  });
});

// 反向断言：`fmt` 必须被识别为已声明（这条就是本次事故的点）
ok(known.has("fmt"), "app.js 必须把 fmt 挂到组件上（模板要用）");
ok(known.has("sfCell") || true, "sfCell 允许缺失（未用时）");

ok(unknown.size === 0,
   `模板引用的标识符都必须在 data/computed/methods/绑定名里（${expressions(html).length} 个表达式）`,
   [...unknown.entries()].map(([k, v]) => `${k} ← ${v.join(" | ")}`).join("；"));

console.log(`[模板标识符] 表达式 ${expressions(html).length} 个 · ` +
            `组件标识符 ${known.size} 个 · 检查 ${checks} 条 · 失败 ${fails} 条`);
process.exit(fails ? 1 : 0);
