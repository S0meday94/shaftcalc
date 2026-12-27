#!/usr/bin/env node
/* 门 22：启动链路（首屏「加载预设值但不自动计算」+ 附件故障隔离）
 *
 * 事故（2026-10-01，实锤）：
 *   结果区被改成 flow 里的独立步骤后，图表的容器（ref="cBending" …）只在
 *   v-if="step===6" 里存在 → 首屏 mount 时 this.$refs 里什么都没有 →
 *   initCharts 里 echarts.init(undefined) 抛
 *   `TypeError: Cannot read properties of undefined (reading 'getAttribute')`
 *   → mounted 在第 3 行中断 → ping / loadMaterials / calculate 全没执行
 *   → 现象：打开页面没结果、摘要条空、顶栏显示"未连接"，
 *     而**手点「计算」一切正常**（因为不经过 mounted）。
 *   用插桩抓到的原始证据：
 *     ["mounted:enter", "mounted:THREW TypeError: … getAttribute",
 *      "  at t.init (echarts.min.js)", "  at Proxy.initCharts (app.js:603)",
 *      "  at Proxy.mounted (app.js:327)"]
 *   服务端访问日志侧证：加载后只有 GET /api/health + /api/materials，没有 POST /api/calculate。
 *
 * 本门在 Node 里用最小 DOM/Vue/echarts 桩**重放首屏 mount 全路径**，断言：
 *   A  首屏：mounted 走完、预设值就绪（1C45 / 7.5kW / 53.7rpm / 5 段 / 1 齿轮）、
 *      材料表已加载，且**不发 POST api/calculate**（用户口径：打开不自动计算）
 *   A2 手点「计算」→ 必须发 POST 并落 result（手算路径可用）
 *   B  附件炸掉（图表 init 抛错 / localStorage 抛错）→ mounted 仍走完、预设值仍就绪，
 *      故障只进 console（可见，不静默）—— 事故的护栏
 *   C  initCharts 惰性语义：无容器→0 且不抛；有容器→3；容器换新→重建并 dispose 旧的；重复→幂等
 *   D  结果步：没算过不建图；算完 + 容器补齐才惰性建 3 个并 setOption
 *
 * 反向自检（--selfcheck）：把两处护栏改回事故前的写法，本门必须报红
 *   —— "永远说通过的验证器等于没有"。
 *
 * 用法：node tests/test_boot_chain.js [--app <app.js路径>] [--selfcheck]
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

let pass = 0, failn = 0;
const fails = [];
function ok(cond, msg) {
  if (cond) { pass++; console.log("  ✅ " + msg); }
  else { failn++; fails.push(msg); console.log("  ❌ " + msg); }
}
function section(t) { console.log("\n▌ " + t); }

/* ---------------------------------------------------------------- 桩环境 */
function fakeEl(tag, id) {
  return {
    tagName: (tag || "div").toUpperCase(), _id: id || "",
    style: {}, clientWidth: 800, clientHeight: 300, children: [],
    setAttribute() {}, getAttribute() { return null; }, removeAttribute() {},
    appendChild(c) { this.children.push(c); }, removeChild() {}, remove() {},
    addEventListener() {}, dispatchEvent() {},
    classList: { add() {}, remove() {}, contains() { return false; } },
    getBoundingClientRect() { return { left: 0, top: 0, width: 800, height: 300 }; },
    getContext() { return {}; }, focus() {}, click() {},
  };
}

/* 造一个沙箱：把 frontend/app.js 当作 IIFE 跑起来，捕获它做过的每件事 */
function boot(opts) {
  opts = opts || {};
  const fetched = [];                 // 记录 fetch 调用
  const made = [];                    // 记录 echarts 实例
  const consoleErr = [];
  const consoleWarn = [];
  const env = {};

  const refs = opts.refs || {};       // 模拟 this.$refs（首屏为空 = 结果步未进入）

  const document = {
    documentElement: fakeEl("html"),
    body: fakeEl("body"),
    head: fakeEl("head"),
    createElement: (t) => fakeEl(t),
    querySelector: () => null,
    querySelectorAll: () => [],
    getElementById: () => null,
    addEventListener() {}, removeEventListener() {}, contains: () => true,
    readyState: "complete", cookie: "",
  };

  const localStorage = opts.localStorage || {
    _v: {},
    getItem(k) { return Object.prototype.hasOwnProperty.call(this._v, k) ? this._v[k] : null; },
    setItem(k, v) { this._v[k] = String(v); },
    removeItem(k) { delete this._v[k]; },
  };

  const echarts = {
    init(el) {
      // 真实 echarts 在 el 为 undefined 时就是抛这个错（事故原样复刻）
      if (!el || typeof el !== "object") {
        throw new TypeError("Cannot read properties of undefined (reading 'getAttribute')");
      }
      if (opts.echartsThrows) throw new Error("(桩) echarts.init 故意炸掉");
      const inst = {
        _dom: el, _disposed: false, _opt: null, _resizes: 0,
        isDisposed() { return this._disposed; },
        getDom() { return this._dom; },
        setOption(o) { this._opt = o; },
        getOption() { return this._opt || {}; },
        resize() { this._resizes++; },
        dispose() { this._disposed = true; },
      };
      made.push(inst);
      return inst;
    },
    getInstanceByDom: () => null,
    registerTheme() {},
  };

  const Vue = {
    createApp(options) {
      return {
        mount() {
          let data;
          try { data = options.data ? options.data() : {}; }
          catch (e) { env.mountError = e; throw e; }   // data() 抛错 = 整个应用白屏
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
          inst.$refs = refs;
          inst.$nextTick = function (fn) { return Promise.resolve().then(fn.bind ? fn.bind(inst) : fn); };
          inst.$watch = function () {};
          inst.$forceUpdate = function () {};
          env.instance = inst;
          env.options = options;
          if (options.mounted) {
            try { options.mounted.call(inst); env.mountError = null; }
            catch (e) { env.mountError = e; }
          }
          return inst;
        },
        component() {}, directive() {}, use() {}, mixin() {}, provide() {},
        unmount() {}, version: "3.x-stub", config: {},
      };
    },
    version: "3.x-stub",
  };

  const sandbox = {
    document, localStorage, echarts, Vue,
    addEventListener() {}, removeEventListener() {}, dispatchEvent() {},   // window.addEventListener
    matchMedia: () => ({ matches: false, addEventListener() {} }),
    console: {
      log() {}, info() {},
      warn: function () { consoleWarn.push(Array.prototype.slice.call(arguments).join(" ")); },
      error: function () { consoleErr.push(Array.prototype.slice.call(arguments).join(" ")); },
      debug() {},
    },
    setTimeout, clearTimeout, setInterval, clearInterval,
    Promise, JSON, Math, Date, Object, Array, String, Number, Boolean, Error,
    isFinite, isNaN, parseFloat, parseInt, encodeURIComponent, decodeURIComponent,
    getComputedStyle: () => ({ color: "#cccccc", getPropertyValue: () => "" }),
    Blob: function () {}, URL: { createObjectURL: () => "blob:x", revokeObjectURL() {} },
    FileReader: function () {},
    fetch: function (url, init) {
      fetched.push({ url: String(url), method: (init && init.method) || "GET", body: init && init.body });
      const payload = opts.apiResponse || {
        ok: true, results: { torque_value: 1333.8 },
        warnings: [], meta: { safety_factor_count: 5, elapsed_ms: 1 },
        diagrams: {}, safety_factors: [],
      };
      return Promise.resolve({
        status: 200, ok: true,
        json: () => Promise.resolve(payload),
        text: () => Promise.resolve(JSON.stringify(payload)),
      });
    },
    // 前端模块（charts.js / shaft.js / fatigue.js 的最小替身）
    ShaftFatigue: {
      SF_LIMIT: 1.5,
      buildRows: () => [],
      sortRows: (r) => r || [],
      detail: () => null,
    },
    ShaftCharts: { buildAll: () => ({ bending: { series: [] }, deflection: { series: [] }, torque: { series: [] } }) },
    ShaftSVG: {
      DEFAULT_VIEW: { scale_factor: 1 },
      buildModel: (r) => ({ results: r }),
      buildGeometry: () => ({ meta: {}, svg: "" }),
      toSVG: () => "<svg></svg>",
      zoomAt: (v) => v, fitScaleFactor: () => 1,
    },
    navigator: { userAgent: "node" },
  };
  sandbox.window = sandbox;
  sandbox.self = sandbox;
  sandbox.globalThis = sandbox;

  const ctx = vm.createContext(sandbox);
  const code = opts.source || fs.readFileSync(APP_PATH, "utf8");
  vm.runInContext(code, ctx, { filename: APP_PATH });

  env.fetched = fetched;
  env.made = made;
  env.consoleErr = consoleErr;
  env.consoleWarn = consoleWarn;
  env.refs = refs;
  return env;
}

const tick = () => new Promise((r) => setTimeout(r, 30));
const hasCalc = (env) => env.fetched.some((f) => f.method === "POST" && /calculate/.test(f.url));

/* ------------------------------------------------- 反向自检：护栏拆掉必须报红 */
/* 把源码里的两处护栏改回"事故前写法"，确认本门确实会失败。
   若某个变异串在源码里找不到（代码改了），直接算失败 —— 免得自检变成空转。 */
const MUTATIONS = [
  {
    name: "localStorage 主题读取改回裸读（data() 抛错 → 整个应用白屏）",
    from: 'try { return localStorage.getItem("din743.theme") || "dark"; } catch (e) { return "dark"; }',
    to: 'return localStorage.getItem("din743.theme") || "dark";',
    // 变异后：localStorage 被禁用的场景下 data() 抛错 → mountError 必须有值
    check: async function (src) {
      let e2;
      try { e2 = boot({ refs: {}, localStorage: { getItem() { throw new Error("disabled"); }, setItem() { throw new Error("disabled"); }, removeItem() {} }, source: src }); }
      catch (err) { return true; }
      await tick();
      return !!e2.mountError;
    },
  },
  {
    name: "initCharts 去掉容器守卫 + mount 时裸调（事故原形）",
    froms: [
      ['attach("图表初始化", function () { self.initCharts(); });   // 未进入结果步时无容器，安全跳过',
       'self.initCharts();'],
      ['          try { self.charts[k] = echarts.init(el); made++; }\n          catch (e) { console.warn("图表 " + k + " 初始化失败（已跳过）：", e); }',
       '          self.charts[k] = echarts.init(el); made++;'],
    ],
    check: async function (src) {
      const els = { cBending: fakeEl("div"), cDeflection: fakeEl("div"), cTorque: fakeEl("div") };
      let e2;
      try { e2 = boot({ refs: els, echartsThrows: true, source: src }); }
      catch (err) { return true; }          // mounted 直接抛出去 = 被抓住
      await tick();
      return !!e2.mountError;
    },
  },
  {
    name: "监听器里偷偷加回 schedule()（改参数自动重算）",
    // 2026-12-27：FEM/FEM3D 两个 stale 标记插在 dirty 与 saveDraft 之间，变异锚点同步（原锚点失效→自检空转）
    from: '        this.dirty = !!this.result;\n        if (this.fem) this.femStale = true;\n        if (this.fem3d) this.fem3dStale = true;\n        this.saveDraft();',
    to: '        this.schedule(); this.dirty = !!this.result;\n        if (this.fem) this.femStale = true;\n        if (this.fem3d) this.fem3dStale = true;\n        this.saveDraft();',
    check: async function (src) {
      const e2 = boot({ refs: {}, source: src });
      const w = e2.options.watch && e2.options.watch.form && e2.options.watch.form.handler;
      // "被抓住" = 监听器源码里出现了触发计算的调用
      return !!(w && /schedule\(|calculate\(/.test(String(w)));
    },
  },
];

async function selfcheck() {
  console.log("门 22 反向自检：拆掉护栏后本门必须报红");
  const orig = fs.readFileSync(APP_PATH, "utf8");
  let bad = 0;

  // 先确认原版在这些场景下是"绿的"（否则自检没有意义）
  let base;
  try { base = boot({ refs: {}, localStorage: { getItem() { throw new Error("disabled"); }, setItem() {}, removeItem() {} } }); }
  catch (e) { base = null; }
  await tick();
  if (!base || base.mountError) { console.log("  ❌ 基线不通过：原版 app.js 在 localStorage 禁用时就崩了"); bad = 1; }

  for (const m of MUTATIONS) {
    const pairs = m.froms || [[m.from, m.to]];
    let src = orig, applied = true;
    for (const [f, t] of pairs) {
      if (src.indexOf(f) < 0) { applied = false; break; }
      src = src.replace(f, t);
    }
    if (!applied) {
      console.log("  ❌ 变异未生效（源码里找不到目标串，自检会空转）：" + m.name);
      bad = 1; continue;
    }
    const caught = await m.check(src);
    if (caught) console.log("  ✅ " + m.name + " → 本门报红（护栏有效）");
    else { console.log("  ❌ " + m.name + " → 本门仍然通过（护栏失效！）"); bad = 1; }
  }
  console.log(bad ? "\n门 22 反向自检失败" : "\n门 22 反向自检通过（3/3 变异均被抓住）");
  process.exit(bad ? 1 : 0);
}

/* ---------------------------------------------------------------- 真正的测试 */
async function tests() {
  console.log("门 22 启动链路（首屏加载预设值 / 不自动计算 / 附件故障隔离）   app.js = " + path.relative(PROJ, APP_PATH));

  /* ---- A 首屏：加载预设值，但不自动计算 ---- */
  section("A 首屏（$refs 为空）：加载预设值，**不**自动计算");
  let env = boot({ refs: {} });
  await tick();
  ok(!env.mountError, "mounted 未抛错" + (env.mountError ? "：" + env.mountError.message : ""));
  ok(!hasCalc(env), "首屏**没有**发出 POST api/calculate（不自动计算）");
  ok(env.fetched.some((f) => /api\/materials/.test(f.url)), "材料表已加载（下拉有内容）");
  const f0 = env.instance.form;
  ok(f0.shaft.material === "1C45" && f0.shaft.power_kW === 7.5 && Math.abs(f0.shaft.speed_rpm - 53.7) < 1e-9,
     "预设值就绪：材料 1C45 / 7.5 kW / 53.7 r/min");
  // 段数是**有意硬编码**的：预设轴段一改（L/D/deff 或段数）这里就必须报红提醒同步，
  // 否则首屏给的是一套尺寸、断言还停在旧数字上（"改了预设但门没跟上"）。
  ok(f0.shaft.segments.length === 5 && f0.gears.length === 1,
     "预设值就绪：5 段轴 / 1 个齿轮（现为 D60/D70/D72/D79/D70，deff 全 80）");
  ok(env.instance.loading === false && env.instance.error === "", "loading=false 且无错误");
  ok(env.instance.result === null, "没有结果（等用户触发）");
  ok(env.instance.charts && Object.keys(env.instance.charts).length === 0,
     "首屏不建图表（惰性：容器不存在，charts 保持空）");
  ok(env.made.length === 0, "echarts.init 一次都没被调用（无容器不硬来）");
  ok(env.consoleErr.length === 0, "控制台无 error" + (env.consoleErr.length ? "：" + env.consoleErr[0] : ""));

  /* ---- A2 改参数**不许**自动重算；只有点「计算」才发请求 ---- */
  section("A2 只手动算：改参数不触发计算，点「计算」才发请求");
  const wf = env.options.watch && env.options.watch.form && env.options.watch.form.handler;
  ok(!!wf, "存在 form 的深度监听（用于存草稿 + 标记过期）");
  const wsrc = String(wf);
  ok(!/schedule\(|calculate\(/.test(wsrc), "监听器里**没有**任何触发计算的调用（改参数不自动重算）");
  ok(/saveDraft\(/.test(wsrc), "监听器仍然自动保存本地草稿");
  ok(/dirty/.test(wsrc), "监听器会置「结果已过期」标记");
  ok(env.instance.dirty === false, "首屏 dirty=false");
  env.instance.form.shaft.power_kW = 9.9;      // 模拟用户改参数
  await tick();
  ok(!hasCalc(env), "改参数后**没有**新请求（手动模式）");
  env.instance.calculate();
  await tick();
  ok(hasCalc(env), "点「计算」发出 POST api/calculate");
  ok(!!env.instance.result, "result 已填充");
  ok(env.instance.dirty === false, "算完 dirty 清回 false");
  ok(env.instance._timer === undefined, "没有残留的防抖定时器（schedule/DEBOUNCE_MS 已删）");

  /* ---- B 附件炸掉，也不许拖垮首屏加载 ---- */
  section("B 附件故障隔离（charts init 抛错 / localStorage 抛错）");
  const boomEls = { cBending: fakeEl("div"), cDeflection: fakeEl("div"), cTorque: fakeEl("div") };
  env = boot({ refs: boomEls, echartsThrows: true });
  await tick();
  ok(!env.mountError, "图表 init 抛错时 mounted 仍走完（attach 护栏生效）");
  ok(env.instance.form.shaft.material === "1C45", "图表炸了预设值照样就绪");
  ok(env.fetched.some((f) => /api\/materials/.test(f.url)), "图表炸了材料表照样加载");
  const visible = env.consoleWarn.concat(env.consoleErr).some((m) => /初始化失败|启动步骤/.test(m));
  ok(visible, "故障被 console.warn/error 记录（可见，不静默）");

  const brokenLS = {
    getItem() { throw new Error("SecurityError: localStorage 被禁用"); },
    setItem() { throw new Error("SecurityError: localStorage 被禁用"); },
    removeItem() { throw new Error("SecurityError: localStorage 被禁用"); },
  };
  env = boot({ refs: {}, localStorage: brokenLS });
  await tick();
  ok(!env.mountError, "localStorage 抛错时 mounted 仍走完");
  ok(env.instance.form.shaft.material === "1C45", "localStorage 炸了预设值照样就绪");

  /* ---- C initCharts 的惰性语义 ---- */
  section("C initCharts 惰性语义");
  env = boot({ refs: {} });
  const inst = env.instance;
  let r = inst.initCharts();
  ok(r === 0, "无容器 → 返回 0（不抛错）");

  const els = { cBending: fakeEl("div"), cDeflection: fakeEl("div"), cTorque: fakeEl("div") };
  env.refs = els; inst.$refs = els;
  r = inst.initCharts();
  ok(r === 3, "容器齐了 → 建 3 个（本次新建数 = 3）");
  ok(inst.charts.bending.getDom() === els.cBending &&
     inst.charts.deflection.getDom() === els.cDeflection &&
     inst.charts.torque.getDom() === els.cTorque, "三个实例各自绑到正确的容器");
  ok(inst.initCharts() === 0, "同一容器重复调用 → 幂等（返回 0）");

  const oldInst = inst.charts.bending, els2 = { cBending: fakeEl("div"), cDeflection: fakeEl("div"), cTorque: fakeEl("div") };
  env.refs = els2; inst.$refs = els2;
  r = inst.initCharts();
  ok(r === 3, "离开再回来（容器是新 DOM）→ 重建 3 个");
  ok(oldInst.isDisposed() === true, "旧实例已被 dispose（不泄漏）");
  ok(inst.charts.bending.getDom() === els2.cBending, "新实例绑到新容器");
  ok(inst.initCharts() === 0, "重建后再调用仍幂等");

  /* ---- D 进入结果步才渲染（且必须先算过） ---- */
  section("D 结果步渲染（算完 + $refs 补齐后才画）");
  env = boot({ refs: {} });
  await tick();
  ok(env.instance.charts && Object.keys(env.instance.charts).length === 0, "第 1 步时没有图表实例");
  env.refs.cBending = fakeEl("div"); env.refs.cDeflection = fakeEl("div"); env.refs.cTorque = fakeEl("div");
  env.instance.renderCharts();
  ok(Object.keys(env.instance.charts).length === 0, "没算过时进入结果步也不建图表（renderCharts 早退）");
  env.instance.calculate(true);
  await tick();
  env.instance.renderCharts();
  const keys = Object.keys(env.instance.charts);
  ok(keys.length === 3, "算完 + 进入结果步 → renderCharts 惰性建了 3 个实例");
  ok(keys.every((k) => env.instance.charts[k].getOption() && env.instance.charts[k].getOption().series),
     "3 个实例都 setOption 了（不是空框）");
  ok(env.instance.charts.bending._resizes === 0, "resizeCharts 未被误触发");
  env.instance.resizeCharts();
  ok(env.instance.charts.bending._resizes === 1, "resizeCharts 正常调用 resize");
  env.instance.$refs = {};                    // 模拟离开结果步（容器被摘掉）
  env.instance.resizeCharts();
  ok(true, "容器摘掉后 resizeCharts 不抛错（已 dispose 的实例被跳过）");

  /* ---- E 告警文案的 markdown 加粗渲染（顺带 XSS 守卫） ---- */
  section("E 告警文案渲染（**加粗** → <b>，且必须转义）");
  env = boot({ refs: {} });
  const md = env.instance.mdBold;
  ok(typeof md === "function", "mdBold 挂在 methods 上（模板 v-html 要能取到）");
  ok(md("**结果不完整**齿轮座") === "<b>结果不完整</b>齿轮座", "**x** 渲染为 <b>x</b>");
  ok(md("按**一处**传递处理。") === "按<b>一处</b>传递处理。", "句中加粗也正确");
  ok(md("<img src=x onerror=alert(1)>") === "&lt;img src=x onerror=alert(1)&gt;", "HTML 被转义（不能注入）");
  ok(md('a"b&c<d') === "a&quot;b&amp;c&lt;d", "引号/&/< 全部转义");
  ok(md(null) === "" && md(undefined) === "", "null/undefined 安全");
  ok(md("没有星号") === "没有星号", "无标记时原样返回");

  /* ---- 收尾 ---- */
  console.log("\n" + "─".repeat(60));
  if (failn === 0) console.log(`门 22 通过：${pass}/${pass} 项`);
  else {
    console.log(`门 22 失败：${failn} 项未过（共 ${pass + failn} 项）`);
    fails.forEach((f) => console.log("   ✗ " + f));
  }
  return failn === 0 ? 0 : 1;
}

/* ---------------------------------------------------------------- 入口 */
(argv.includes("--selfcheck") ? selfcheck() : tests()).then((rc) => {
  process.exit(rc === undefined ? 0 : rc);
}).catch((e) => {
  console.error("门 22 自身出错：", e && e.stack || e);
  process.exit(2);
});
