#!/usr/bin/env node
/* 门 26：草稿 / 导入文件的 schema 兼容（防「新字段 → 点某步整页白屏」）
 *
 * 事故（2026-10-01，用户报「点击载荷谱的 flow 按钮会变为空白页」）：
 *   restoreDraft / importDraft 原本都是 `this.form = d` —— **整体替换**。
 *   于是**旧草稿（新字段出现之前存的）里没有 spectrum 键** → `form.spectrum === undefined`
 *   → 点第 ⑨ 步渲染 `form.spectrum.enabled` 抛
 *       TypeError: Cannot read properties of undefined (reading 'enabled')
 *   → Vue 捕获后**整棵组件树渲染失败 → 整页白屏**。
 *
 *   实测证据（浏览器，8010）：把一个缺 spectrum 的草稿写进 localStorage → 刷新 → 点第 ⑨ 步
 *     → document.querySelector('main').innerText.trim().length === 0（空白页）
 *     → console: "Cannot read properties of undefined (reading 'enabled')"
 *   而第 1~8 步完全正常 —— 因为只有第 ⑨ 步的模板引用 form.spectrum。
 *
 *   为什么难查：① 全新会话（无草稿）永远复现不了，必须**有旧草稿**；
 *              ② 页面其它功能全部正常，只有点那一步才白屏；
 *              ③ 白屏后 console 只有一行 TypeError，没有堆栈指向「草稿」。
 *   P4b 加 connections 时踩过同一个坑（当时只在 restoreDraft 里补了 connections 一个键），
 *   本轮加 spectrum 又踩一次 —— 所以改成通用结构补全（mergeForm）。
 *
 * 本门在 Node 里用最小 Vue/DOM 桩加载真实 app.js，直接驱动 restoreDraft / importDraft，断言：
 *   A 结构完整性：恢复后 form 的**对象键路径集合** == sampleForm() 的（缺失的新字段被补默认）
 *   B 用户数据不丢：草稿里给过的值必须保留
 *   C connections 缺失 → 补 `[]`（「未声明连接」语义），**不是** sampleForm 的默认平键(60/80)
 *   D spectrum 缺失 → 补出完整默认（enabled=false）→ 第 ⑨ 步模板不会再取到 undefined
 *   E 草稿类型错乱（spectrum/notch 给成字符串）→ 不崩、回落默认结构
 *   F 恢复草稿**不发 POST**（用户口径：打开不自动计算）
 *   G importDraft 走同一条补全路径（旧版本导出的 JSON 工况文件）
 *
 * 反向自检（--selfcheck）：把三处改回整体替换 / 去掉 connections 特判 → 本门必须报红。
 *   「永远说通过的验证器等于没有」。
 *
 * 用法：node tests/test_draft_compat.js [--app <app.js路径>] [--selfcheck]
 */
"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");

const PROJ = path.resolve(__dirname, "..");
const argv = process.argv.slice(2);
const APP_PATH = (function () {
  const i = argv.indexOf("--app");
  return i >= 0 && argv[i + 1] ? path.resolve(argv[i + 1]) : path.join(PROJ, "frontend", "app.js");
})();
const SELFCHECK = argv.indexOf("--selfcheck") >= 0;

let pass = 0, failn = 0;
const failures = [];
function check(name, cond, detail) {
  if (cond) { pass++; console.log("  ✅ " + name); }
  else {
    failn++; failures.push(name + (detail ? " — " + detail : ""));
    console.log("  ❌ " + name + (detail ? " — " + detail : ""));
  }
}

/* ------------------------------------------------------------------ 沙箱 */
/* 只需要 data() + methods（不跑 mounted）—— 比门 22 的桩小得多：
   restoreDraft 是纯同步逻辑（只依赖 localStorage + this.form + $nextTick）。 */
function boot(opts) {
  opts = opts || {};
  const store = Object.assign({}, opts.store || {});
  const fetched = [];

  const localStorage = {
    getItem(k) { return Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null; },
    setItem(k, v) { store[k] = String(v); },
    removeItem(k) { delete store[k]; },
    _store: store,
  };

  const documentStub = {
    documentElement: { setAttribute() {}, getAttribute() { return "dark"; } },
    querySelector() { return null; },
    querySelectorAll() { return []; },
    getElementById() { return null; },
    createElement() {
      return { style: {}, classList: { add() {}, remove() {} }, appendChild() {}, click() {}, setAttribute() {} };
    },
    addEventListener() {}, removeEventListener() {},
    body: { appendChild() {}, classList: { add() {}, remove() {} } },
  };

  let captured = null;
  const Vue = {
    createApp(options) {
      captured = options;
      return {
        mount() {
          const data = options.data ? options.data() : {};
          const inst = Object.assign({}, data);
          Object.keys(options.computed || {}).forEach(function (k) {
            Object.defineProperty(inst, k, {
              configurable: true, enumerable: true,
              get() { return options.computed[k].call(inst); },
            });
          });
          Object.keys(options.methods || {}).forEach(function (k) {
            inst[k] = options.methods[k].bind(inst);
          });
          inst.$nextTick = function (fn) { return Promise.resolve().then(() => fn.call(inst)); };
          inst.$watch = function () {}; inst.$forceUpdate = function () {};
          // **刻意不调用 mounted**：本门只测恢复/导入这两条同步路径。
          return inst;
        },
        component() {}, directive() {}, use() {}, mixin() {}, provide() {},
        unmount() {}, version: "3.x-stub", config: {},
      };
    },
    version: "3.x-stub",
  };

  function FileReaderStub() {
    const self = this;
    this.result = opts.fileText || "";
    this.readAsText = function () { if (self.onload) self.onload(); };   // 同步触发，便于断言
  }

  const sandbox = {
    document: documentStub, localStorage, Vue, FileReader: FileReaderStub,
    addEventListener() {}, removeEventListener() {}, dispatchEvent() {},
    matchMedia: () => ({ matches: false, addEventListener() {} }),
    console: { log() {}, info() {}, warn() {}, error() {}, debug() {} },
    setTimeout, clearTimeout, setInterval, clearInterval,
    Promise, JSON, Math, Date, Object, Array, String, Number, Boolean, Error,
    isFinite, isNaN, parseFloat, parseInt, encodeURIComponent, decodeURIComponent,
    getComputedStyle: () => ({ color: "#cccccc", getPropertyValue: () => "" }),
    Blob: function () {}, URL: { createObjectURL: () => "blob:x", revokeObjectURL() {} },
    fetch: function (url, init) {
      fetched.push({ url: String(url), method: (init && init.method) || "GET" });
      return Promise.resolve({
        status: 200, ok: true,
        json: () => Promise.resolve({ ok: true, results: {}, warnings: [], meta: {}, diagrams: {}, safety_factors: {} }),
        text: () => Promise.resolve("{}"),
      });
    },
    ShaftFatigue: { SF_LIMIT: 1.5, buildRows: () => [], sortRows: (r) => r || [], detail: () => null },
    ShaftCharts: { buildAll: () => ({ bending: { series: [] }, deflection: { series: [] }, torque: { series: [] } }) },
    ShaftSVG: {
      DEFAULT_VIEW: { scale_factor: 1 },
      buildModel: (r) => ({ results: r }), buildGeometry: () => ({ meta: {}, svg: "" }),
      toSVG: () => "<svg></svg>", zoomAt: (v) => v, fitScaleFactor: () => 1,
    },
    navigator: { userAgent: "node" },
  };
  sandbox.window = sandbox;
  sandbox.self = sandbox;
  sandbox.globalThis = sandbox;

  const ctx = vm.createContext(sandbox);
  const code = opts.source || fs.readFileSync(APP_PATH, "utf8");
  vm.runInContext(code, ctx, { filename: APP_PATH });
  if (!captured) throw new Error("app.js 没有调用 Vue.createApp（桩失配）");

  const inst = Vue.createApp(captured).mount();
  return { inst, options: captured, localStorage, fetched, store };
}

/* --------------------------------------------------- 工具：对象键路径集合 */
/* 只展开对象，数组当叶子（数组元素是用户数据，结构随草稿变，不应参与比对）。 */
function shape(o, prefix) {
  let out = [];
  if (o && typeof o === "object" && !Array.isArray(o)) {
    Object.keys(o).forEach(function (k) {
      const p = prefix ? prefix + "." + k : k;
      out.push(p);
      out = out.concat(shape(o[k], p));
    });
  }
  return out.sort();
}

const DEFAULT_KEY = "din743.draft";
const hasPost = (env) => env.fetched.some((f) => f.method === "POST");

/* 造一份「旧草稿」：以 sampleForm 为底，按 drop 列表删键。 */
function oldDraft(env, drop, overrides) {
  const d = JSON.parse(JSON.stringify(env.inst.form));
  (drop || []).forEach(function (k) {
    if (k.indexOf(".") >= 0) { const [a, b] = k.split("."); if (d[a]) delete d[a][b]; }
    else delete d[k];
  });
  return Object.assign(d, overrides || {});
}

/* ------------------------------------------------------------ 断言主体 */
function runAssertions(src) {
  // ---------- 基线：全新会话（无草稿）结构完整 ----------
  const env0 = boot({ source: src });
  const baseShape = shape(env0.inst.form);

  // ---------- D/①：缺 spectrum 的旧草稿（本轮事故原形） ----------
  {
    const env = boot({ source: src, store: { [DEFAULT_KEY]: JSON.stringify(oldDraft(env0, ["spectrum"])) } });
    env.inst.restoreDraft();
    const f = env.inst.form;
    check("① 缺 spectrum 的旧草稿：恢复后 form.spectrum 存在（第 ⑨ 步不再取到 undefined）",
          !!f.spectrum && typeof f.spectrum === "object",
          "form.spectrum=" + JSON.stringify(f.spectrum));
    check("① 缺 spectrum 的旧草稿：spectrum 补出完整默认（enabled=false 且含全部参数）",
          !!f.spectrum && f.spectrum.enabled === false &&
          ["bins", "total_hours", "total_events", "z_cycles_per_rev", "q_sigma", "q_tau",
           "N_D", "N_S", "D_M", "D_M_alt", "S_min"].every((k) => k in f.spectrum),
          JSON.stringify(f.spectrum));
    check("① 缺 spectrum 的旧草稿：恢复后对象键路径集合 == sampleForm()（结构完整）",
          JSON.stringify(shape(f)) === JSON.stringify(baseShape),
          "差集=" + JSON.stringify(shape(f).filter((k) => baseShape.indexOf(k) < 0)));
    check("① 恢复草稿不发 POST（打开不自动计算）", !hasPost(env));
  }

  // ---------- C/②：P4b 之前的老草稿（连 connections 都没有） ----------
  {
    const env = boot({ source: src, store: { [DEFAULT_KEY]: JSON.stringify(oldDraft(env0, ["spectrum", "notch.connections"])) } });
    env.inst.restoreDraft();
    const conns = env.inst.form.notch && env.inst.form.notch.connections;
    check("② 缺 connections 的老草稿：补成空列表（不是默认平键 60/80）",
          Array.isArray(conns) && conns.length === 0,
          "connections=" + JSON.stringify(conns));
    check("② 缺 connections 的老草稿：结构仍完整",
          JSON.stringify(shape(env.inst.form)) === JSON.stringify(baseShape));
  }

  // ---------- B/③：用户数据不丢 ----------
  {
    const env = boot({
      source: src,
      store: { [DEFAULT_KEY]: JSON.stringify(oldDraft(env0, ["spectrum"], {
        shaft: Object.assign({}, JSON.parse(JSON.stringify(env0.inst.form.shaft)), { material: "34CrNiMo6", power_kW: 9.9 }),
      })) },
    });
    env.inst.restoreDraft();
    const sh = env.inst.form.shaft;
    check("③ 用户数据保留：material=34CrNiMo6 / power_kW=9.9 原样恢复",
          sh.material === "34CrNiMo6" && sh.power_kW === 9.9,
          JSON.stringify({ material: sh.material, power_kW: sh.power_kW }));
    check("③ 用户数据保留的同时结构仍完整（补的默认键不覆盖用户值）",
          !!env.inst.form.spectrum && env.inst.form.spectrum.enabled === false);
  }

  // ---------- E/④：草稿类型错乱不崩 ----------
  {
    const env = boot({
      source: src,
      store: { [DEFAULT_KEY]: JSON.stringify(oldDraft(env0, [], { spectrum: "坏字符串", notch: 12345 })) },
    });
    let threw = null;
    try { env.inst.restoreDraft(); } catch (e) { threw = e; }
    const f = env.inst.form;
    check("④ 草稿字段类型错乱：restoreDraft 不抛异常", !threw, threw && String(threw.message));
    check("④ 类型错乱时回落默认结构（spectrum 是对象、notch 是对象）",
          !!f.spectrum && typeof f.spectrum === "object" && !!f.notch && typeof f.notch === "object",
          JSON.stringify({ spectrum: typeof f.spectrum, notch: typeof f.notch }));
  }

  // ---------- G/⑤：importDraft 同一条路径 ----------
  {
    const draftJson = JSON.stringify(oldDraft(env0, ["spectrum"]));
    const env = boot({ source: src, fileText: draftJson });
    const ev = { target: { files: [{ name: "old.json" }], value: "x" } };
    let threw = null;
    try { env.inst.importDraft(ev); } catch (e) { threw = e; }
    check("⑤ importDraft 不抛异常", !threw, threw && String(threw.message));
    check("⑤ 导入旧版 JSON 工况文件：spectrum 同样被补全（否则点第 ⑨ 步白屏）",
          !!env.inst.form.spectrum && env.inst.form.spectrum.enabled === false,
          "form.spectrum=" + JSON.stringify(env.inst.form.spectrum));
    check("⑤ 导入旧版 JSON：结构完整",
          JSON.stringify(shape(env.inst.form)) === JSON.stringify(baseShape));
  }
}

/* ------------------------------------------------- 主流程 */
console.log("════ 门 26：草稿/导入 schema 兼容（app.js: " + path.relative(PROJ, APP_PATH) + "）════");
runAssertions();
console.log();

/* ------------------------------------------------- 反向自检 */
const MUTATIONS = [
  {
    name: "restoreDraft 改回整体替换 `this.form = d`（事故原形）",
    from: "this.form = mergeForm(d);",
    to: "this.form = d;",
  },
  {
    name: "importDraft 改回整体替换 `self.form = d`",
    from: "self.form = mergeForm(d);",
    to: "self.form = d;",
  },
  {
    name: "去掉 connections 的空列表特判（旧草稿会被塞进默认平键）",
    from: "if (!patch.notch || !Array.isArray(patch.notch.connections)) merged.notch.connections = [];",
    to: "",
  },
];

function selfcheck() {
  console.log("════ 反向自检：把补全拆掉，本门必须报红 ════");
  const orig = fs.readFileSync(APP_PATH, "utf8");
  let bad = 0;
  for (const m of MUTATIONS) {
    if (orig.indexOf(m.from) < 0) {
      bad++;
      console.log(`  ❌ 「${m.name}」变异串在源码里找不到 —— 自检本身失效（代码改了？）：${m.from.slice(0, 60)}`);
      continue;
    }
    const mutated = orig.replace(m.from, m.to);
    const savedP = pass, savedF = failn, savedFailures = failures.slice();
    pass = 0; failn = 0; failures.length = 0;
    let caught = 0, note = "";
    try {
      const lines = [];
      const origLog = console.log;
      console.log = (...a) => lines.push(a.join(" "));
      runAssertions(mutated);
      console.log = origLog;
      caught = failn;
      note = failures[0] || "";
    } catch (err) {
      caught = 1; note = "（构造/运行异常，也算被抓到）" + String(err.message);
    }
    pass = savedP; failn = savedF; failures.length = 0; failures.push(...savedFailures);
    if (caught > 0) {
      console.log(`  ✅ 「${m.name}」被抓到（报红 ${caught} 条）　例：${note.slice(0, 110)}`);
    } else {
      bad++;
      console.log(`  ❌ 「${m.name}」没被抓到 —— 本门对该故障无判别力！`);
    }
  }
  console.log();
  if (bad) {
    console.log(`❌ 反向自检失败（${bad}/${MUTATIONS.length} 个变异逃过）—— 这道门不可信`);
    process.exit(1);
  }
  console.log(`🎉 反向自检通过（${MUTATIONS.length}/${MUTATIONS.length} 全部被抓到）→ 断言有判别力`);
  process.exit(0);
}

if (SELFCHECK) selfcheck();

if (failn) {
  console.log(`❌ 门 26 失败（${pass} 通过 / ${failn} 失败）`);
  failures.forEach((f) => console.log("   - " + f));
  process.exit(1);
}
console.log(`🎉 门 26 通过（${pass}/${pass}）`);
process.exit(0);
