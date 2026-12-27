/* DIN743 轴校核 · Web 前端（W3 表单/图表 + W4 轴图/疲劳系数页）
 *  表单 → POST /api/calculate → 概览（关键结果 + 三图 + 危险截面）
 *                              / 轴图（SVG，缩放/拖拽，来自 frontend/shaft.js）
 *                              / 疲劳系数（位置清单 + 分组明细，来自 frontend/fatigue.js）
 *  曲线数值直接来自 API 响应，不在前端做任何换算（保证"图表数值 == API 数值"）。
 *  计算逻辑全部在后端（与桌面版同源），前端只负责录入与呈现。
 */
(function () {
  "use strict";
  var API = "api";                       // 相对路径：dev 根挂载 / W5 Caddy 前缀映射都成立
  var DRAFT_KEY = "din743.draft";        // 浏览器本地草稿（W5：匿名 + 本地草稿）
  // 概览三图的容器名。结果区是 flow 里的独立步骤（v-if="step===6"），
  // 所以容器**只在第 6 步存在于 DOM** —— 首屏 mount 时 $refs 必然为空。
  var CHART_REF = { bending: "cBending", deflection: "cDeflection", torque: "cTorque" };

  var SCALAR_LABELS = [
    ["total_length", "轴总长", "mm"], ["torque_value", "扭矩 T", "N·m"],
    ["gear_dm", "齿轮 dm", "mm"], ["o_gear_force", "齿轮合力点", "mm"],
    ["gear_force_t", "切向力 Ft", "N"], ["gear_force_radial", "径向力 Fr", "N"],
    ["gear_force_axial", "轴向力 Fa", "N"],
    ["Fr_DE_bearing", "DE 支反力", "N"], ["Fr_NDE_bearing", "NDE 支反力", "N"],
    ["Fr_xy_DE_total", "DE 径向(合)", "N"], ["Fr_xz_DE_total", "DE 周向(合)", "N"],
    ["Fa_DE_bearing", "DE 附加轴向力", "N"], ["Fa_NDE_bearing", "NDE 附加轴向力", "N"],
    ["Mxy_DE_bearing_mid", "DE 中心 Mxy", "N·m"], ["Mxz_DE_bearing_mid", "DE 中心 Mxz", "N·m"],
    ["FrM_DE_bearing_mid", "DE 中心 M 合", "N·m"],
    ["Mxy_NDE_bearing_mid", "NDE 中心 Mxy", "N·m"], ["Mxz_NDE_bearing_mid", "NDE 中心 Mxz", "N·m"],
    ["FrM_NDE_bearing_mid", "NDE 中心 M 合", "N·m"],
    ["Fs_DE_bearing", "DE 静载当量", "N"], ["Fs_NDE_bearing", "NDE 静载当量", "N"]
  ];

// 轴承参数分两组：**基础**常显（位置/宽度/类型），**高级**单独起一小节（始终展开）
// （系数、安装方式平时不用改；摊平会把第 2 步撑得很长）。两组合起来 == 原来的全量。
var bearingBase = [
  { k: "position", label: "中心位置 mm", step: 0.01 },
  { k: "T", label: "宽度 T mm", step: 0.01 },
  { k: "group", label: "类型", options: ["圆锥滚子轴承", "深沟球轴承", "角接触球轴承", "圆柱滚子轴承", "球面滚子轴承"] }
];
var bearingAdv = [
  { k: "a", label: "压力中心距 a", step: 0.01 },
  { k: "e", label: "判断系数 e", step: 0.01 },
  { k: "Y", label: "轴向系数 Y", step: 0.01 },
  { k: "a_ball", label: "球轴承 a", step: 0.01 },
  { k: "R", label: "附加力系数 R", step: 0.01 },
  { k: "mounting", label: "安装", options: ["正装", "反装"] },
  { k: "mounting_style", label: "轴向固定", options: ["单侧固定", "双侧固定", "浮动"] }
];
var bearingFields = bearingBase.concat(bearingAdv);

  var gearFields = [
    { k: "name", label: "名称", text: true },
    { k: "position", label: "中点位置 mm", step: 0.1 },
    { k: "z", label: "齿数 z", step: 1 },
    { k: "mn", label: "模数 mn", step: 0.1 },
    { k: "alpha_n", label: "压力角 αn", step: 1 },
    { k: "beta_n", label: "螺旋角 βn", step: 0.1 },
    { k: "b", label: "齿宽 b mm", step: 0.1 },
    { k: "hand", label: "旋向", options: ["右旋", "左旋"] },
    { k: "power_kW", label: "功率 kW", step: 0.1 },
    // 扭矩角色（P4d）：自动 = 现状（合并后位置最左算输入）；选了输入/输出就按您选的算
    { k: "role", label: "功率角色", options: ["自动", "输入", "输出"] }
  ];

  // 键连接（平键/花键）已移到"连接元件"列表（P4b：只有声明了的才校核）。
  // 这里只保留仍然全局生效的参数。
  var notchFields = [
    { k: "undercut_standard", label: "退刀槽标准", options: ["-", "DIN509E", "DIN509F"] },
    { k: "parallel_key_count", label: "平分键数", options: ["单键", "双键"] },
    { k: "u_notch_pos", label: "U 缺口位置" }, { k: "u_notch_t", label: "U 缺口 t" }, { k: "u_notch_r", label: "U 缺口 r" },
    { k: "v_notch_pos", label: "V 缺口位置" }, { k: "v_notch_t", label: "V 缺口 t" },
    { k: "rect_notch_pos", label: "矩形缺口位置" }, { k: "rect_notch_t", label: "矩形 t" },
    { k: "rect_notch_m", label: "矩形 m" }, { k: "rect_notch_r", label: "矩形 r" },
    { k: "trans_hole_pos", label: "横向孔位置" }, { k: "trans_hole_r", label: "横向孔 r" }
  ];

  var stressFields = [
    { k: "axial", label: "拉压", options: ["常量", "交变", "脉动"] },
    { k: "torsion", label: "扭转", options: ["常量", "交变", "脉动"] },
    { k: "bending", label: "弯曲", options: ["常量", "交变", "脉动"] },
    { k: "Kzd", label: "Kzd 修正" }, { k: "Kt", label: "Kt 修正" }, { k: "Kb", label: "Kb 修正" }
  ];

  var fatigueCols = [
    { k: "label", label: "位置" }, { k: "position", label: "坐标 mm" }, { k: "diameter", label: "直径 mm" },
    { k: "SF", label: "SF" }, { k: "SB", label: "SB" }, { k: "type", label: "类型" }
  ];

  function bearing(pos) {
    return { position: pos, group: "圆锥滚子轴承", mounting: "正装", mounting_style: "单侧固定",
             T: 26.25, a: 25.0, e: 0.42, Y: 1.43, a_ball: 25.0, R: 0.5 };
  }

  // 示例工况 S1（5 段阶梯轴 + 平键），用于打开即可计算。
  // 轴段尺寸由用户 2026-10-01 指定（D60→D79 逐级放大，deff 统一 80）；总长 **322.82 mm**。
  // ⚠️ 改动这段会**同时**影响「首屏预设」与「载入示例」按钮（两者都调 sampleForm()），
  //    且门 22 断言了段数 —— 改段数必须同步改 `tests/test_boot_chain.js`。
  function sampleForm() {
    return {
      shaft: { material: "1C45", power_kW: 7.5, speed_rpm: 53.7, direction: "顺时针",
        segments: [ { length: 120,   diameter: 60, inner: 0, deff: 80, Rz: 25 },
                    { length: 78,    diameter: 70, inner: 0, deff: 80, Rz: 25 },
                    { length: 44,    diameter: 72, inner: 0, deff: 80, Rz: 25 },
                    { length: 57.57, diameter: 79, inner: 0, deff: 80, Rz: 25 },
                    { length: 23.25, diameter: 70, inner: 0, deff: 80, Rz: 25 } ] },
      bearings: { DE: bearing(164.03), NDE: bearing(312.7) },
      // 齿轮中心位置由用户 2026-10-01 指定为 216 mm（落在第 3 段 D72 内；
      // 齿宽 52 → 齿轮带 190~242，左端探进第 2 段 D70 —— b 大于该段长度，跨段属正常几何）。
      gears: [ { name: "齿轮1", position: 216, z: 65, mn: 3.0, alpha_n: 20, beta_n: 15,
                 b: 52, hand: "右旋", power_kW: 7.5, role: "自动" } ],
      ext_loads: [],
      // connections: 连接元件列表。**默认空** —— 用户不声明就不校核，
      // 不设"默认平键"（用户明确口径）。旧字段仅为兼容保留，给了 connections 时以它为准。
      // 退刀槽标准：预设显式取 DIN509E —— 改动前该字段没接线、恒按 DIN509E 算，
      // 所以写成 DIN509E 才能让首屏结果与改动前**逐位一致**；"-" 是显式的不查表
      // （r=0、无应力集中），选了它退刀槽的安全系数会明显变大。
      notch: { key_type: "平键", undercut_standard: "DIN509E", parallel_key_count: "单键",
               // 示例数据是"DE 侧一把平键"：中点 60、长 80（区间 20~100，整段落在第 1 段 D60 内），
               // 显式列出来；齿轮座(216)没有连接，所以那里不出校核截面。
               connections: [{ type: "parallel_key", position: 60, length: 80,
                               attached_to: "", name: "键1", role: "自动" }],
               parallel_key_pos: 60, parallel_key_len: 80,
               splined_key_pos: 0, splined_key_len: 0, splined_key_d: 0, splined_key_z: 0, splined_key_b: 0,
               u_notch_pos: 0, u_notch_t: 0, u_notch_r: 0, v_notch_pos: 0, v_notch_t: 0,
               rect_notch_pos: 0, rect_notch_t: 0, rect_notch_m: 0, rect_notch_r: 0,
               trans_hole_pos: 0, trans_hole_r: 0 },
      stress_types: { axial: "脉动", torsion: "脉动", bending: "交变", Kzd: 1, Kt: 1, Kb: 1 },
      // 载荷谱（DIN 743-4）：默认**不启用**，要用户显式勾选。空分箱 = 什么都不算。
      // 载荷走比例口径（基准工况 = 1.0）；循环数留空 = 由转速/时间占比/事件占比自动换算。
      spectrum: {
        enabled: false,
        bins: [],
        total_hours: 48000,
        total_events: 7.2e6,
        z_cycles_per_rev: 1,
        q_sigma: 5, q_tau: 8,
        N_D: 1000000, N_S: 1000,
        D_M: 0.3, D_M_alt: 1.0, S_min: 1.2,
        use_all_bins_force: false
      }
    };
  }

  // ---- 草稿/导入文件的 schema 补全 --------------------------------------------------
  // 为什么必须有这个：restoreDraft / importDraft 原本都是 `this.form = d` **整体替换**，
  // 于是**旧草稿（旧版本存的）里没有的键会变成 undefined**；模板里 `form.spectrum.enabled`
  // 这种在 undefined 上取属性的写法会抛 TypeError，被 Vue 捕获后**整棵组件树渲染失败
  // → 整页白屏**。用户看到的现象是「点步条上的载荷谱就变空白页」。
  //
  // 这个坑已经踩过两次：P4b 加 connections 时在 restoreDraft 里补了 connections 一个键；
  // 2026-10-01 加 spectrum 时又踩一次（只有点第 ⑨ 步才渲染那段模板，所以「只有载荷谱白屏」）。
  // 因此这次改成通用的结构补全：**以 sampleForm() 为骨架**，草稿只覆盖同名键。
  // 以后再新增字段无需再改这里。
  //
  // 顺带的意义：用户浏览器里**已经坏了**的旧草稿，下次打开会被自动补全修好，不必手清 localStorage。
  function deepMerge(base, patch) {
    if (patch === undefined || patch === null) return base;
    if (Array.isArray(base)) return Array.isArray(patch) ? patch : base;   // 数组：整体替换
    if (base && typeof base === "object") {
      // 类型不符（对象位置给了标量/数组）→ 忽略草稿值，保留默认，宁可用默认值也不能让结构崩
      if (!patch || typeof patch !== "object" || Array.isArray(patch)) return base;
      var out = {};
      Object.keys(base).forEach(function (k) {          // 只遍历默认骨架的键 → 已废弃字段自然丢弃
        out[k] = (k in patch) ? deepMerge(base[k], patch[k]) : base[k];
      });
      return out;
    }
    return patch;                                        // 基本类型：采用草稿值
  }

  function mergeForm(d) {
    var patch = (d && typeof d === "object") ? d : {};
    var merged = deepMerge(sampleForm(), patch);
    // 特殊规则：connections 缺失时的语义是「未声明连接 → 不校核、扭矩不传递」（空列表），
    // **不是**回落到 sampleForm() 里那套默认平键（60/80）—— 否则旧草稿会被凭空塞进一把键。
    if (!patch.notch || !Array.isArray(patch.notch.connections)) merged.notch.connections = [];
    // 数组是整体替换（不走骨架），所以逐条补 P4d 的 role 缺省（旧草稿没有这个键）
    (merged.gears || []).forEach(function (g) { if (!g.role) g.role = "自动"; });
    (merged.notch.connections || []).forEach(function (c) { if (!c.role) c.role = "自动"; });
    return merged;
  }

  // 典型工况预设（点一次填 5 箱）：比例按文档示例 A 的幅值比给，
  // 与"启动冲击峰值单独成箱"这条纪律一致。用户可直接改数值。
  var SPECTRUM_PRESETS = [
    { label: "满载启动峰值", trigger: "每次启停", k_torque: 1.0, k_force: 1.0, k_axial: 1.0,
      time_share: 0.05, event_share: 0.20 },
    { label: "满载匀速", trigger: "每次行程", k_torque: 0.405, k_force: 0.405, k_axial: 0.405,
      time_share: 0.35, event_share: 0.20 },
    { label: "空载启动", trigger: "每次启停", k_torque: 0.619, k_force: 0.619, k_axial: 0.619,
      time_share: 0.05, event_share: 0.133 },
    { label: "空载匀速", trigger: "每次行程", k_torque: 0.25, k_force: 0.25, k_axial: 0.25,
      time_share: 0.35, event_share: 0.133 },
    { label: "制动减速（反向）", trigger: "每次制动", k_torque: 0.667, k_force: 0.667, k_axial: 0.667,
      time_share: 0.20, event_share: 0.333 }
  ];

  // 谱判定域 → 人话（后端给的是英文枚举）
  var SPECTRUM_DOMAIN = {
    infinite: "无限寿命",
    finite: "有限寿命",
    static: "准静态域 → 改 DIN 743-2",
    no_load: "无载荷",
    inconsistent: "口径矛盾",
    "n/a": "—"
  };

  var app = Vue.createApp({
    data: function () {
      return {
        API: API, form: sampleForm(), materials: [], result: null,
        loading: false, error: "", warnings: [], ok: false, meta: {},
        // localStorage 可能被禁用（隐私模式/禁用 Cookie）→ 读它必须带护栏，
        // 否则 data() 直接抛错、整个应用挂不起来（白屏）。门 22 抓出来的。
        theme: (function () {
          try { return localStorage.getItem("din743.theme") || "dark"; } catch (e) { return "dark"; }
        })(),
        bearingFields: bearingFields, bearingBase: bearingBase, bearingAdv: bearingAdv,
        gearFields: gearFields,
        notchFields: notchFields, stressFields: stressFields,
        fatigueCols: fatigueCols,
        SFLimit: ShaftFatigue.SF_LIMIT,
        _quiet: false, draftSavedAt: "", draftRestored: false,
        dirty: false,                       // 参数改了但还没重算 → 结果已过期
        // ---------------- W4 ----------------
        // 注意：`charts` **刻意不放进 data** —— ECharts 实例一旦进了 Vue 的深响应式
        // 代理，内部大对象会被递归代理（性能塌方 + 内部状态被改坏）。
        // 它作为普通实例属性挂在 ctx 上（initCharts 里首次赋值）。
        shaftView: { width: 1000, height: 360,
                     scale_factor: ShaftSVG.DEFAULT_VIEW.scale_factor, offset_x: 0, offset_y: 0 },
        shaftMeta: null, shaftSvgHtml: "", dragging: false,
        step: 1,
        summaryOpen: false,                 // 手机端底部摘要抽屉的展开状态
        fatigueSel: null, fatigueSort: { key: "SF", dir: 1 },
        // 分布型预设（仿 KISSsoft）的两级联动下拉。**刻意只放组件里、不放进 form.spectrum**：
        // payload() 是把 form.spectrum 整体发给后端的，而请求体 extra="forbid" ——
        // 多带一个 UI 键就 422（use_all_bins_force 当年就是这么踩的，见 payload 里的 delete）。
        dist_mode: "binomial", dist_p: "1/2", distHint: "",
        // FEM 任务看板（SC-015/SC-017）：GET /api/fem/tasks → 运行/排队/上限 + 最近一条任务
        // 只是展示用的运行期状态，不进 form、不进 payload。
        femTasks: null,
        fem: null, femLoading: false, femError: "", femStale: false,
        fem3d: null, fem3dLoading: false, fem3dError: "", fem3dStale: false
      };
    },
    computed: {
      // 计算完整性（SC-005 / P0-05）：partial 结果必须显著标注，不得当正式结果展示。
      partialErrors: function () {
        var r = this.result;
        if (!r || r.calculation_status !== "partial") return [];
        return (r.diagnostics || []).filter(function (d) {
          return d && (d.severity === "ERROR" || d.severity === "FATAL");
        });
      },
      totalLength: function () {
        return (this.form.shaft.segments || []).reduce(function (a, s) { return a + (+s.length || 0); }, 0);
      },
      fieldsFilled: function () {
        return this.form.shaft.segments.length + " 段 / " + this.form.gears.length + " 齿轮 / "
             + this.form.ext_loads.length + " 外载";
      },
      // ---------------- 分步向导（第一步：做壳） ----------------
      // ---------------- 每步的小结果预览（Step 2） ----------------
      // 就地提示"这一步还缺什么"（不必等点计算才报 422）
      stepHint: function () {
        var f = this.form;
        if (this.step >= 6) return "";        // 结果步没有"缺什么"的输入提示
        if (this.step === 1) {
          if (!f.shaft.material) return "请选择材料";
          if (!(+f.shaft.power_kW > 0)) return "功率需 > 0";
          if (!(+f.shaft.speed_rpm > 0)) return "转速需 > 0";
        } else if (this.step === 2) {
          var i = (f.shaft.segments || []).findIndex(function (s) { return !(+s.length > 0) || !(+s.diameter > 0); });
          if (i >= 0) return "第 " + (i + 1) + " 段轴：长度与直径必须 > 0";
        } else if (this.step === 3) {
          var g = (f.gears || [])[0];
          if (!g) return "至少需要一个齿轮（或改用外部载荷）";
          if (!(+g.position > 0)) return "齿轮缺中点位置 (mm)";
          if (!(+g.z > 0) || !(+g.mn > 0)) return "齿轮缺齿数 z / 模数 mn";
        } else if (this.step === 4) {
          var bad = (f.notch.connections || []).find(function (c) {
            return c.type !== "none" && (!(+c.position > 0) || !(+c.length > 0));
          });
          if (bad) return "连接「" + (bad.name || bad.type) + "」缺中心位置或长度（「不校核」的行可留空）";
        }
        return "";
      },
      // 第②步预览：直接用表单里的轴段/支承/齿轮画轴示意（**不依赖计算结果**）
      previewShaft: function () {
        if (!window.ShaftSVG) return "";
        var segs = (this.form.shaft.segments || []).filter(function (s) {
          return +s.length > 0 && +s.diameter > 0;
        });
        if (!segs.length) return "";
        var r = { shaft_segments: segs.map(function (s) {
          return { length: +s.length, diameter: +s.diameter };
        }) };
        var g = (this.form.gears || [])[0];
        if (g && +g.position > 0 && +g.b > 0) {
          r.o_gear_force = +g.position;
          r.gear_info = { width: +g.b, start: +g.position - +g.b / 2, end: +g.position + +g.b / 2 };
        }
        ["DE", "NDE"].forEach(function (side) {
          var b = (this.form.bearings || {})[side];
          if (b && +b.position > 0 && +b.T > 0) {
            r["o_" + side + "_bearing_mid"] = +b.position;
            r[side + "_bearing_T"] = +b.T;
          }
        }, this);
        var view = { width: 880, height: 200, scale_factor: 0.45, offset_x: 0, offset_y: 0 };
        try {
          return ShaftSVG.toSVG(ShaftSVG.buildGeometry(ShaftSVG.buildModel({ results: r }), view, this.theme));
        } catch (e) { return ""; }
      },
      // 第③步预览：支反力与齿轮分力（有结果才有）
      previewReactions: function () {
        var r = (this.result || {}).results;
        if (!r) return null;
        var rows = [["Fr_DE_bearing", "DE 支反力"], ["Fr_NDE_bearing", "NDE 支反力"],
                    ["gear_force_t", "齿轮 Ft"], ["gear_force_radial", "齿轮 Fr"],
                    ["gear_force_axial", "齿轮 Fa"]];
        var out = [];
        rows.forEach(function (kv) {
          if (typeof r[kv[0]] === "number") out.push({ label: kv[1], v: fmt(r[kv[0]], 1), u: "N" });
        });
        return out.length ? out : null;
      },
      // 第④步预览：按声明的连接**将会**生成的校核截面（纯几何，不依赖结果）
      previewSections: function () {
        var out = [];
        (this.form.notch.connections || []).forEach(function (c) {
          if (c.type === "none" || !(+c.position > 0) || !(+c.length > 0)) return;
          var nm = c.name || { parallel_key: "平键", splined: "花键", interference: "过盈" }[c.type] || c.type;
          if (c.type === "interference") {
            out.push({ label: nm, pos: "只登记 · 不出截面" });
            return;
          }
          out.push({ label: nm + " 起始", pos: fmt(+c.position - +c.length / 2, 2) + " mm" });
          out.push({ label: nm + " 结束", pos: fmt(+c.position + +c.length / 2, 2) + " mm" });
        });
        return out;
      },
      // 第⑤步预览：校核结论（有结果才有）
      previewCheck: function () {
        var s = this.summary;
        if (!s) return null;
        var v = parseFloat(s.sf);
        return { material: this.form.shaft.material, torque: s.torque, sf: s.sf, sfAt: s.sfAt,
                 limit: this.SFLimit || 1.5, pass: isFinite(v) && v >= (this.SFLimit || 1.5) };
      },
      steps: function () {
        var f = this.form, segs = (f.shaft.segments || []);
        var s2 = segs.length > 0 && segs.every(function (s) { return (+s.length > 0 && +s.diameter > 0); });
        var s3 = (f.gears || []).length > 0 && (f.gears || []).every(function (g) {
          return g.position !== null && g.position !== undefined && +g.position > 0 && +g.z > 0 && +g.mn > 0;
        });
        var s4 = (f.notch.connections || []).every(function (c) {
          return c.type === "none" || (+c.position > 0 && +c.length > 0);
        });
        var s1 = !!f.shaft.material && +f.shaft.power_kW > 0 && +f.shaft.speed_rpm > 0;
        // 结果（概览/轴图/疲劳系数）也是流程里的**独立步骤**，不再在每个输入步里重复显示。
        // 疲劳步带徽标：有超标截面显示 ⚠N，否则显示截面数 —— 结论在步条上就看得见。
        var rows = this.fatigueRows || [];
        var unsafeN = rows.filter(function (r) { return r.unsafe; }).length;
        return [
          { k: 1, label: "工况与材料", ok: s1 },
          { k: 2, label: "轴段与支承", ok: s2 },
          { k: 3, label: "载荷", ok: s3 },
          { k: 4, label: "连接与缺口", ok: s4 },
          { k: 5, label: "校核设置", ok: true },
          { k: 6, label: "概览", ok: !!this.result, res: true, pend: !this.result },
          { k: 7, label: "轴图", ok: !!this.result, res: true, pend: !this.result },
          { k: 8, label: "疲劳系数", ok: !!this.result, res: true, res2: true, pend: !this.result,
            badge: unsafeN ? "⚠" + unsafeN : (rows.length ? String(rows.length) : "") },
          // 第 ⑨ 步：载荷谱（DIN 743-4）。谱有自己的启用开关与分箱，
          // 「未算」在这里的含义是"没启用或没分箱"，故 pend 的判据是 spectrumResult。
          { k: 9, label: "载荷谱", ok: !!this.spectrumResult, res: true,
            pend: !this.spectrumResult,
            badge: this.spectrumBadge },
          { k: 10, label: "FEM 校核", ok: !!(this.fem && this.fem.ok && !this.femStale), res: true,
            pend: !(this.fem && this.fem.ok),
            badge: (this.fem && this.fem.ok) ? (this.femStale ? "⟳" : String((this.fem.sections || []).length)) : "" }
        ];
      },
      // ---------------- 载荷谱（DIN 743-4）----------------
      // ---- 分布型预设（仿 KISSsoft）：下拉 1 的选项 + 下拉 2 的联动选项 ----
      distModes: function () { return (typeof SpectrumDist !== "undefined") ? SpectrumDist.MODES : []; },
      distMode: function () {
        var k = this.dist_mode, ms = this.distModes;
        for (var i = 0; i < ms.length; i++) { if (ms[i].key === k) return ms[i]; }
        return ms[0] || { key: "", label: "", p: null, hint: "" };
      },
      distPOptions: function () { return this.distMode.p || []; },
      spectrumResult: function () {
        var sp = (this.result || {}).spectrum;
        if (!sp || !sp.sections || !sp.sections.length) return null;
        return sp;
      },
      spectrumOpt: function () {
        return (this.spectrumResult && this.spectrumResult.options) || this.form.spectrum || {};
      },
      spectrumBins: function () {
        var sp = this.spectrumResult; if (!sp) return [];
        return (sp.bins || []).map(function (b) {
          return {
            index: b.index, label: b.label || "—", trigger: b.trigger || "",
            k_torque: fmt(b.k_torque, 3),
            torque: (b.torque_Nm === null || b.torque_Nm === undefined) ? "—" : fmt(b.torque_Nm, 1),
            speed: (b.speed_rpm === null || b.speed_rpm === undefined) ? "—" : fmt(b.speed_rpm, 1),
            hours: (b.hours === null || b.hours === undefined) ? "—" : fmt(b.hours, 1),
            events: (b.events === null || b.events === undefined) ? "—" : fmt(b.events, 4),
            cycles_b: (b.cycles_bending === null || b.cycles_bending === undefined) ? "—" : fmt(b.cycles_bending, 4),
            cycles_t: (b.cycles_torsion === null || b.cycles_torsion === undefined) ? "—" : fmt(b.cycles_torsion, 4)
          };
        });
      },
      spectrumRows: function () {
        var sp = this.spectrumResult; if (!sp) return [];
        var out = [];
        (sp.sections || []).forEach(function (s) {
          [["bending", "弯曲 σ"], ["torsion", "扭转 τ"]].forEach(function (pair) {
            var d = pair[0], x = s[d]; if (!x) return;
            var id = s.key + "·" + d;
            if (x.status !== "ok") {
              out.push({ id: id, label: s.key, position: s.position, direction: pair[1],
                         v: "—", KK: "—", a_eq: "—", A_DK: "—", S: "—",
                         domain: x.status === "no_load" ? "无载荷" : "无强度值",
                         N_L: "—", life: x.note || "", warn: false });
              return;
            }
            var lifeTxt = (s.life && s.life.governing === d && s.life.note) ? s.life.note : "";
            out.push({
              id: id, label: s.key, position: s.position, direction: pair[1],
              v: fmt(x.v, 4), KK: fmt(x.KK, 4), a_eq: fmt(x.a_eq, 4), A_DK: fmt(x.A_DK, 4),
              S: (typeof x.S === "number" ? fmt(x.S, 3) : String(x.S)),
              domain: SPECTRUM_DOMAIN[x.domain] || x.domain,
              N_L: (typeof x.N_L === "number" ? fmt(x.N_L, 4) : "—"),
              life: lifeTxt, warn: x.domain === "static"
            });
          });
        });
        return out;
      },
      spectrumCompositeRows: function () {
        var sp = this.spectrumResult; if (!sp) return [];
        return (sp.sections || []).map(function (s) {
          var c = s.composite || {};
          var t = c.terms || {};
          return {
            key: s.key, label: s.key, position: s.position,
            term_b: fmt(t.term_b, 4), term_tau: fmt(t.term_tau, 4), term_zd: fmt(t.term_zd, 4),
            S: (typeof c.S === "number" ? fmt(c.S, 4) : String(c.S === undefined ? "—" : c.S)),
            S_alt: (typeof c.S_alt === "number" ? fmt(c.S_alt, 4) : String(c.S_alt === undefined ? "—" : c.S_alt)),
            domain: SPECTRUM_DOMAIN[c.domain] || (c.domain || "—"),
            unsafe: c.domain === "finite"
          };
        });
      },
      spectrumWarnings: function () {
        return (this.spectrumResult && this.spectrumResult.warnings) || [];
      },
      spectrumLifeNotes: function () {
        var sp = this.spectrumResult; if (!sp) return [];
        return (sp.sections || []).map(function (s) {
          return (s.life && s.life.note) ? (s.key + "（" + fmt(s.position, 0) + " mm）：" + s.life.note) : "";
        }).filter(function (x) { return !!x; });
      },
      spectrumBadge: function () {
        var sp = this.spectrumResult;
        if (!sp) return "";
        var finite = (sp.sections || []).filter(function (s) {
          return (s.composite || {}).domain === "finite";
        }).length;
        return finite ? "⚠" + finite : String((sp.meta || {}).section_count || "");
      },
      summary: function () {
        var r = (this.result || {}).results, sf = this.fatigueRows || [];
        if (!r || !r.torque_value) return null;
        // 取最低安全系数：行对象里 SF 是原始数（可能是 "inf" 字符串），
        // SF_display 是显示串（"∞"/"—"）。**两个都要认**，否则摘要条会显示 "—"。
        var minRow = null;
        sf.forEach(function (x) {
          var raw = (typeof x.SF === "number") ? x.SF : parseFloat(x.SF_display);
          if (!isFinite(raw)) return;
          if (minRow === null || raw < minRow.raw) {
            minRow = { raw: raw, position: x.position, unsafe: !!x.unsafe };
          }
        });
        return {
          torque: fmt(r.torque_value, 2),
          sf: minRow ? fmt(minRow.raw, 2) : "—",
          sfAt: minRow ? "@ " + fmt(minRow.position, 0) + " mm" : "",
          unsafe: !!(minRow && (minRow.unsafe || minRow.raw < (this.SFLimit || 1.5))),
          count: (this.result.meta || {}).safety_factor_count,
          notes: (this.result.warnings || []).length,
          ms: (this.result.meta || {}).elapsed_ms
        };
      },
      keyResults: function () {
        var r = (this.result || {}).results || {};
        return SCALAR_LABELS.filter(function (x) { return r[x[0]] !== undefined; })
          .map(function (x) { return { k: x[0], label: x[1], unit: x[2], v: fmt(r[x[0]], 4) }; });
      },
      stressRows: function () {
        var s = ((this.result || {}).diagrams || {}).stress || {};
        return (s.top || []).map(function (r) {
          return { position: fmt(r.position, 2), diameter: fmt(r.diameter, 1),
                   sigma_mv: fmt(r.sigma_mv, 3), tau_mv: fmt(r.tau_mv, 3),
                   bending_moment_total: fmt(r.bending_moment_total, 2), torque: fmt(r.torque, 2) };
        });
      },
      stressMax: function () {
        var s = ((this.result || {}).diagrams || {}).stress || {};
        return s.point_count ? { point_count: s.point_count } : null;
      },
      // ---------------- W4：轴图 ----------------
      shaftModel: function () {
        return ShaftSVG.buildModel(this.result);
      },
      // ---------------- W4：疲劳系数 ----------------
      fatigueRows: function () {
        return (this.result && window.ShaftFatigue) ? ShaftFatigue.buildRows(this.result) : [];
      },
      fatigueSorted: function () {
        return ShaftFatigue.sortRows(this.fatigueRows, this.fatigueSort.key, this.fatigueSort.dir);
      },
      fatigueDetail: function () {
        if (!this.result || !this.fatigueSel) return null;
        return ShaftFatigue.detail(this.result, this.fatigueSel);
      }
    },
    watch: {
      // ⚠️ 分布类型联动必须用 **watch**，不能用同一元素上的 `@change`：
      //    `v-model` 与 `@change` 编译后挂在同一个 select 上，**两者的调用顺序不保证**。
      //    实测：@change 先跑 ⇒ 读到的 this.dist_mode 还是**旧值** ⇒ 联动拿到上一个分布的
      //    defaultP（二项 1/2），切到指数分布时 p 停在 1/2 —— 而 1/2 的指数表没对过账。
      //    watch 一定在数据赋值**之后**触发，顺序确定。
      dist_mode: function () { this.onDistModeChange(); },
      form: { deep: true, handler: function () {
        if (this._quiet) return;
        // ★ 用户口径（2026-10-01）：改参数**绝不自动重算**，必须手动点「计算」。
        //   所以这里只做两件事：① 存本地草稿；② 标记"结果已过期"——
        //   手动模式下最危险的失误是拿旧结果当新结果看，必须显式提示。
        this.dirty = !!this.result;
        if (this.fem) this.femStale = true;
        if (this.fem3d) this.fem3dStale = true;
        this.saveDraft();
      } }
    },
    mounted: function () {
      var self = this;
      // ★ 纪律（2026-10-01 事故后写入）：mounted 里的"附件"（主题/图表/联网/草稿）
      //   任何一项失败，都必须只进控制台，**绝不能把最后的 calculate() 带走**。
      //   实测事故：结果区改成 v-if 步骤后，图表容器在首屏不存在 →
      //   echarts.init(undefined) 抛 TypeError → mounted 在第 3 行中断 →
      //   ping/loadMaterials/calculate 全没执行 → 表现为"打开没有结果、
      //   摘要条空、显示未连接"，而手点「计算」一切正常（因为不经过 mounted）。
      function attach(label, fn) {
        try { fn(); }
        catch (e) { console.error("启动步骤「" + label + "」失败（已忽略，不影响自动计算）：", e); }
      }
      attach("主题", function () { document.documentElement.setAttribute("data-theme", self.theme); });
      attach("小分栏常开", function () { self.lockDetails(); });
      attach("图表初始化", function () { self.initCharts(); });   // 未进入结果步时无容器，安全跳过
      attach("连通性检查", function () { self.ping(); });
      attach("材料表", function () { self.loadMaterials(); });
      attach("草稿恢复", function () { self.restoreDraft(); });
      attach("尺寸监听", function () {
        window.addEventListener("resize", function () {
          self.resizeCharts();
          if (self.step === 7) self.refreshShaft();
        });
      });
      // ★ 打开页面**不自动计算**（用户 2026-10-01 口径）：只把预设值 / 本地草稿 /
      //   材料表加载出来，结果步保持"未计算"（步条灰显）。
      //   真正触发计算的唯一路径：点「计算」按钮 → calculate()。
      //   （历史上这里曾是 calculate()，且输入变化曾走 schedule() 防抖自动重算；
      //     用户 2026-10-01 明确口径：**只手动算**。DEBOUNCE_MS/schedule 已删。）
    },
    methods: {
      // 模板能看到的只有 data/computed/methods —— `fmt` 是模块级函数，必须挂上来。
      // 漏挂的后果：疲劳页**整页渲染抛 TypeError**（fmt is not a function）→ 白屏；
      // 而 Node 侧的门 13 只测 fatigue.js 的纯函数，永远抓不到（实测 2026-10-01）。
      fmt: function (v, d) { return fmt(v, d); },
      fmtSF: function (v) { return fmtSF(v); },
      // 小分栏（<details> 小节）只作分节标题：点击不折叠，内容始终展开。
      // 两重兜底：① 点 summary 阻止默认折叠（summary 里的按钮 / 输入照常可用）；
      //          ② 键盘（空格 / 回车）仍可能触发折叠，由 toggle 事件兜回去立刻重新打开。
      lockDetails: function () {
        if (window.__lockDetails) { return; }
        window.__lockDetails = true;
        document.addEventListener("click", function (e) {
          var t = e.target;
          if (!t || !t.closest || !t.closest("summary")) { return; }
          if (t.closest("button, a, input, select, textarea, label")) { return; }
          e.preventDefault();
        });
        document.addEventListener("toggle", function (e) {
          var d = e.target;
          if (d && d.tagName === "DETAILS" && !d.open) { d.open = true; }
        }, true);
        var all = document.querySelectorAll("details");
        for (var i = 0; i < all.length; i++) { all[i].open = true; }
      },
      // 后端告警文案里有 markdown 的 **加粗** 标记（原本是给纯文本看的），
      // 直接插进 HTML 会露出字面星号。先转义、再把 **x** 换成 <b>x</b> —— 顺序不能反。
      mdBold: function (s) {
        return String(s === null || s === undefined ? "" : s)
          .replace(/[&<>"]/g, function (c) {
            return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c];
          })
          .replace(/\*\*(.+?)\*\*/g, "<b>$1</b>");
      },
      ping: function () {
        var self = this;
        fetch(API + "/health").then(function (r) { return r.json(); }).then(function (h) {
          self.ok = !!h.ok; self.meta = h;
        }).catch(function () { self.ok = false; });
      },
      loadMaterials: function () {
        var self = this;
        fetch(API + "/materials").then(function (r) { return r.json(); })
          .then(function (m) { self.materials = Array.isArray(m) ? m : []; })
          .catch(function () { self.materials = []; });
      },
      loadSample: function () {
        this._quiet = true;
        this.form = sampleForm();
        this.$nextTick(this.calculate);
        // 下一拍恢复自动重算监听
        var self = this; setTimeout(function () { self._quiet = false; }, 0);
      },
      toggleTheme: function () {
        this.theme = this.theme === "dark" ? "light" : "dark";
        document.documentElement.setAttribute("data-theme", this.theme);
        try { localStorage.setItem("din743.theme", this.theme); } catch (e) { /* 存储不可用：忽略 */ }
        this.resizeCharts();
        this.shaftRender();       // 轴图配色随主题
      },
      femRows: function (s) {
        var a = (s.alpha_din || {}), k = (s.kt_fem || {});
        function f(x) { return (x === null || x === undefined || isNaN(x)) ? "—" : (+x).toFixed(2); }
        var rows = [
          { k: "axial", label: "轴向 σ_zd", kt: f(k.axial), alpha: f(a.sigma_zd) },
          { k: "bending", label: "弯曲 σ_b", kt: f(k.bending), alpha: f(a.sigma_b) },
          { k: "torsion", label: "扭转 τ", kt: f(k.torsion), alpha: f(a.tau) }
        ];
        rows.forEach(function (r) {
          var kv = r.kt === "—" ? null : +r.kt, av = r.alpha === "—" ? null : +r.alpha;
          r.ratio = (kv && av) ? (av / kv).toFixed(2) : "—";
        });
        return rows;
      },
      // FEM 任务看板（SC-017）：/api/fem/tasks 的 running/queued/最近任务状态
      refreshFemTasks: function () {
        var self = this;
        fetch(API + "/fem/tasks").then(function (r) { return r.json(); })
          .then(function (j) { if (j && typeof j === "object") self.femTasks = j; })
          .catch(function () { /* 看板拿不到不影响 FEM 本身 */ });
      },
      runFem: function () {
        var self = this;
        if (self.femLoading) return;
        self.femLoading = true; self.femError = "";
        // 计算期间每 2s 刷一次任务状态（后端 /api/fem 是同步的，状态只能从这里看）
        self.refreshFemTasks();
        self._femTimer = setInterval(function () { self.refreshFemTasks(); }, 2000);
        fetch(API + "/fem", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify(self.payload())
        }).then(function (r) {
          return r.json().then(function (j) { return { status: r.status, body: j }; });
        }).then(function (res) {
          if (!res.body || res.body.ok !== true) {
            var errs = (res.body && res.body.errors) || [{ message: "HTTP " + res.status }];
            self.femError = errs.map(function (e) { return (e.field ? "[" + e.field + "] " : "") + e.message; }).join("；");
            return;
          }
          self.fem = res.body; self.femStale = false;
        }).catch(function (e) { self.femError = "请求失败：" + e; })
        .then(function () {
          self.femLoading = false;
          if (self._femTimer) { clearInterval(self._femTimer); self._femTimer = null; }
          self.refreshFemTasks();
        });
      },
      runFem3d: function () {
        var self = this;
        if (self.fem3dLoading) return;
        self.fem3dLoading = true; self.fem3dError = "";
        fetch(API + "/fem3d", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify(self.payload())
        }).then(function (r) {
          return r.json().then(function (j) { return { status: r.status, body: j }; });
        }).then(function (res) {
          if (!res.body || res.body.ok !== true) {
            var errs = (res.body && res.body.errors) || [{ message: "HTTP " + res.status }];
            self.fem3dError = errs.map(function (e) { return (e.field ? "[" + e.field + "] " : "") + e.message; }).join("；");
            return;
          }
          self.fem3d = res.body; self.fem3dStale = false;
        }).catch(function (e) { self.fem3dError = "请求失败：" + e; })
        .then(function () { self.fem3dLoading = false; });
      },
      gotoStep: function (k) {
        // 步号上界必须跟着 steps 数组走：写死 8 时第 ⑨ 步（载荷谱）点不到
        // —— 步条上按钮明明在、点了却被夹回 8（实测抓到）。
        var maxStep = (this.steps || []).length || 9;
        this.step = Math.min(maxStep, Math.max(1, k));
        var self = this;
        // 结果步的容器是 v-if 生成的 → 进入那一刻才存在。
        // 所以进入结果步必须补一次 init+render（否则图表是空框），轴图同理。
        this.$nextTick(function () {
          if (self.step === 6) { self.initCharts(); self.renderCharts(); self.resizeCharts(); }
          else if (self.step === 7) { self.refreshShaft(); }
          else if (self.step === 10) { self.refreshFemTasks(); }
        });
      },
      prevStep: function () { this.gotoStep(this.step - 1); },
      nextStep: function () { this.gotoStep(this.step + 1); },
      saveDraft: function () {
        try {
          localStorage.setItem(DRAFT_KEY, JSON.stringify(this.form));
          this.draftSavedAt = new Date().toLocaleTimeString("zh-CN", { hour12: false });
        } catch (e) { /* 隐私模式/配额满：静默忽略，不影响计算 */ }
      },
      restoreDraft: function () {
        var raw = null;
        try { raw = localStorage.getItem(DRAFT_KEY); } catch (e) { return; }
        if (!raw) return;
        try {
          var d = JSON.parse(raw);
          if (d && d.shaft && d.shaft.segments && d.shaft.segments.length) {
            this._quiet = true;
            // mergeForm 负责补全旧草稿缺失的键（connections / spectrum …）——
            // 直接 `this.form = d` 会让新版本新增的字段变 undefined → 点到对应步骤即白屏。
            this.form = mergeForm(d);
            this.draftRestored = true;
            this.$nextTick(function () { this._quiet = false; }, this);
          }
        } catch (e) { /* 草稿坏了就当没有 */ }
      },
      clearDraft: function () {
        try { localStorage.removeItem(DRAFT_KEY); } catch (e) {}
        this.draftRestored = false; this.draftSavedAt = "";
      },
      exportDraft: function () {
        var blob = new Blob([JSON.stringify(this.form, null, 2)], { type: "application/json" });
        var a = document.createElement("a");
        a.href = URL.createObjectURL(blob);
        a.download = "din743-" + new Date().toISOString().slice(0, 19).replace(/[:T]/g, "") + ".json";
        a.click();
        setTimeout(function () { URL.revokeObjectURL(a.href); }, 4000);
      },
      importDraft: function (ev) {
        var f = ev.target.files && ev.target.files[0];
        if (!f) return;
        var self = this;
        var rd = new FileReader();
        rd.onload = function () {
          try {
            var d = JSON.parse(rd.result);
            if (!d.shaft || !d.shaft.segments) throw new Error("不是 DIN743 工况文件（缺 shaft.segments）");
            self._quiet = true;
            // 导入的可能是**旧版本导出的**工况文件（缺 spectrum 等新字段）→ 同样必须补全，
            // 否则导入后点第 ⑨ 步会白屏（与 restoreDraft 同一个坑）。
            self.form = mergeForm(d);
            self.$nextTick(function () {
              self._quiet = false; self.saveDraft(); self.calculate();
            });
          } catch (e) { self.error = "导入失败：" + e.message; }
        };
        rd.readAsText(f);
        ev.target.value = "";
      },
      addSegment: function () {
        var last = this.form.shaft.segments[this.form.shaft.segments.length - 1] || { diameter: 40, deff: 40 };
        this.form.shaft.segments.push({ length: 60, diameter: last.diameter, inner: 0,
                                        deff: last.deff, Rz: 25 });
      },
      addGear: function () {
        this.form.gears.push({ name: "齿轮" + (this.form.gears.length + 1), position: 200, z: 40,
                               mn: 3, alpha_n: 20, beta_n: 15, b: 40, hand: "右旋", power_kW: 7.5,
                               role: "自动" });
      },
      addExtLoad: function () {
        this.form.ext_loads.push({ type: "radial", position: 80, magnitude: 1000, name: "" });
      },
      addConnection: function () {
        // 类型默认"不校核"，由用户显式选平键/花键 —— 绝不预设平键
        this.form.notch.connections.push({ type: "none", position: null, length: null,
                                           attached_to: "", name: "", dBK: 0, z: 0, b: 0,
                                           role: "自动" });
      },
      // ---------------- 分布型预设（仿 KISSsoft「定义载荷谱」） ----------------
      // 生成器在 frontend/spectrum_preset.js（纯函数，门 30 直接加载同一份源码对拍三张参考表）。
      onDistModeChange: function () {
        var o = this.distPOptions, m = this.distMode;
        // 切分布类型 → 直接用**该分布已与 KISSsoft 对账过的那一档 p**（二项 1/2、指数 2/3）。
        // ⚠️ 不能写成"当前 p 不在新列表里才换"：两族的 p 列表是一样的（同一份分数菜单），
        //    那样从二项切到指数时 p 会**停在 1/2**，而 1/2 的指数表并没有对账过。
        this.dist_p = (m.defaultP != null) ? m.defaultP : (o.length ? o[0] : "");
        this.distHint = m.hint ? ("「" + m.label + "」：" + m.hint) : "";
      },
      applyDistPreset: function () {
        var m = this.distMode;
        if (typeof SpectrumDist === "undefined") {
          this.error = "spectrum_preset.js 没加载 —— 多半是浏览器缓存了旧页面，强刷一次（Ctrl+Shift+R）";
          return;
        }
        if (m.todo) { this.distHint = "⚠ " + m.hint; return; }
        var bins = SpectrumDist.buildBins(m.key, this.dist_p);
        if (!bins) { this.distHint = "⚠ 生成失败：p 取值非法（" + this.dist_p + "）"; return; }
        this.form.spectrum.bins = bins;          // 与「按典型工况填 5 箱」同口径：整体替换
        this.form.spectrum.enabled = true;       // 一键填箱 = 用户明确要用谱
        this.distHint = "✅ 已按「" + m.label + (m.p ? " · p=" + this.dist_p : "") + "」生成 "
          + bins.length + " 个分箱"
          + (m.key === "binomial" && bins.length > 1
             ? "（频率列与 p 无关，是 KISSsoft 的固定列；载荷比按 p 缩放）" : "")
          + " —— 参数已改，点右上「计算」重算";
      },
      // ---------------- 载荷谱分箱编辑 ----------------
      addBin: function (preset) {
        var p = preset || SPECTRUM_PRESETS[0];
        this.form.spectrum.bins.push({
          label: p.label || "", trigger: p.trigger || "",
          k_torque: p.k_torque, k_force: p.k_force, k_axial: p.k_axial,
          speed_rpm: null, time_share: p.time_share, event_share: p.event_share,
          hours: null, events: null, cycles_bending: null, cycles_torsion: null
        });
      },
      removeBin: function (i) { this.form.spectrum.bins.splice(i, 1); },
      clearBins: function () { this.form.spectrum.bins = []; },
      applySpectrumPreset: function () {
        var self = this;
        this.form.spectrum.bins = [];
        SPECTRUM_PRESETS.forEach(function (p) { self.addBin(p); });
        this.form.spectrum.enabled = true;   // 一键填箱 = 用户明确要用谱
      },
      payload: function () {
        var p = JSON.parse(JSON.stringify(this.form));
        var conns = (p.notch.connections || []).filter(function (c) {
          return c && c.type && c.type !== "none";
        });
        conns.forEach(function (c) {
          ["position", "length"].forEach(function (k) { if (!c[k]) delete c[k]; });
          c.dBK = +c.dBK || 0; c.z = +c.z || 0; c.b = +c.b || 0;
          if (!c.attached_to) delete c.attached_to;
          if (!c.name) delete c.name;
        });
        // 空数组 = 明确声明"没有连接"（→ 不产生连接类校核截面、扭矩不传递）
        p.notch.connections = conns;

        // 载荷谱：清掉"空输入框"与 UI 专用键 —— 请求体是 extra="forbid"，
        // 多余的键会 422；而空字符串会让 float 解析失败。留空一律转 null（= 用自动换算）。
        var sp = p.spectrum;
        if (sp) {
          var binNum = ["k_torque", "k_force", "k_axial", "speed_rpm", "time_share",
                        "event_share", "hours", "events", "cycles_bending", "cycles_torsion"];
          sp.enabled = !!sp.enabled;
          sp.bins = (sp.bins || []).map(function (b) {
            var o = { label: b.label || "", trigger: b.trigger || "" };
            binNum.forEach(function (k) {
              var v = b[k];
              o[k] = (v === "" || v === null || v === undefined) ? null : +v;
            });
            // 比例类有默认值且非 Optional → null 会被拒；空 = 1.0
            ["k_torque", "k_force", "k_axial"].forEach(function (k) {
              if (o[k] === null || !isFinite(o[k])) o[k] = 1.0;
            });
            // 可空的数值键：非有限值也转 null（防 NaN 进 JSON）
            ["speed_rpm", "time_share", "event_share", "hours", "events",
             "cycles_bending", "cycles_torsion"].forEach(function (k) {
              if (o[k] !== null && !isFinite(o[k])) o[k] = null;
            });
            return o;
          });
          ["total_hours", "total_events"].forEach(function (k) {
            var v = sp[k];
            sp[k] = (v === "" || v === null || v === undefined || !isFinite(+v)) ? null : +v;
          });
          sp.use_all_bins = sp.use_all_bins_force ? true : null;
          delete sp.use_all_bins_force;
        }
        return p;
      },
      calculate: function () {
        var self = this;
        var p = this.payload();
        var bad = (p.notch.connections || []).some(function (c) {
          return (c.type === "parallel_key" || c.type === "splined") && (!c.position || !c.length);
        });
        if (bad) {
          this.loading = false;
          this.error = "连接元件：选了平键/花键就必须填\"中心位置\"和\"长度\"（键起/止 = 中心 ∓ 长度/2）";
          return;
        }
        // 外载大小必填（SC-004）：空框（被清空）先在前端拦住，别指望后端 422 才告诉用户
        var badExt = (p.ext_loads || []).some(function (l) {
          var v = l.magnitude;
          return v === "" || v === null || v === undefined || isNaN(+v);
        });
        if (badExt) {
          this.loading = false;
          this.error = "外部载荷必须填写载荷大小（径向力/轴向力 N，弯矩 N·m；没有载荷请显式填 0）";
          return;
        }
        this.loading = true;
        this.error = "";
        fetch(API + "/calculate", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify(p)
        }).then(function (r) {
          return r.json().then(function (j) { return { status: r.status, body: j }; });
        }).then(function (res) {
          self.ok = true;
          // 结果不完整（partial，SC-005）：HTTP 200 但 ok=false —— 核心结果照给，
          // 但必须由横幅显著标注"不完整"（partialErrors），不得当正式结果展示。
          var partial = !!(res.body && res.body.calculation_status === "partial" && res.body.results);
          if (!partial && (!res.body || res.body.ok !== true)) {
            var errs = (res.body && res.body.errors) || [{ message: "HTTP " + res.status }];
            self.error = errs.map(function (e) {
              return (e.field ? "[" + e.field + "] " : "") + e.message;
            }).join("；");
            self.warnings = [];
            return;
          }
          self.result = res.body;
          self.warnings = res.body.warnings || [];
          self.dirty = false;            // 结果与当前参数对齐了
          self.syncFatigueSelection();
          self.$nextTick(function () {
            if (self.step === 6) { self.renderCharts(); }
            if (self.step === 7) { self.refreshShaft(); }
          });
        }).catch(function (e) {
          self.ok = false;
          self.error = "请求失败：" + e;
        }).then(function () { self.loading = false; });
      },
      // ---------------- W4：轴图（滚轮缩放 / 拖动 / 适应 / 重置） ----------------
      measureView: function () {
        var host = this.$refs.shaftHost;
        var w = (host && host.clientWidth) ? host.clientWidth : 0;
        if (!w || w < 200) w = 900;
        this.shaftView.width = Math.max(560, Math.min(Math.round(w), 1600));
        this.shaftView.height = 360;
      },
      shaftRender: function () {
        if (!this.result || !window.ShaftSVG) { this.shaftSvgHtml = ""; this.shaftMeta = null; return; }
        var geom = ShaftSVG.buildGeometry(this.shaftModel, this.shaftView, this.theme);
        this.shaftMeta = geom.meta;
        this.shaftSvgHtml = ShaftSVG.toSVG(geom);
      },
      refreshShaft: function () { this.measureView(); this.shaftRender(); },
      _shaftPoint: function (ev) {
        var host = this.$refs.shaftHost;
        if (!host) return { x: 0, y: 0, k: 1 };
        var r = host.getBoundingClientRect();
        var k = r.width > 0 ? this.shaftView.width / r.width : 1;
        return { x: (ev.clientX - r.left) * k, y: (ev.clientY - r.top) * k, k: k };
      },
      shaftWheel: function (ev) {
        this.measureView();
        var p = this._shaftPoint(ev);
        var out = ShaftSVG.zoomAt(this.shaftView, p.x, p.y, ev.deltaY < 0 ? 1 : -1);
        this.shaftView.scale_factor = out.scale_factor;
        this.shaftView.offset_x = out.offset_x;
        this.shaftView.offset_y = out.offset_y;
        this.shaftRender();
      },
      shaftSetScale: function (ev) {
        this.measureView();
        this.shaftView.scale_factor = +ev.target.value;
        this.shaftRender();
      },
      shaftDown: function (ev) {
        if (ev.button !== 0) return;
        this.dragging = true;
        this._drag = { x: ev.clientX, y: ev.clientY };
      },
      shaftMove: function (ev) {
        if (!this._drag) return;
        var host = this.$refs.shaftHost;               // 第 7 步才存在
        if (!host) { this._drag = null; return; }
        var r = host.getBoundingClientRect();
        var k = r.width > 0 ? this.shaftView.width / r.width : 1;
        var dx = (ev.clientX - this._drag.x) * k, dy = (ev.clientY - this._drag.y) * k;
        if (!dx && !dy) return;
        this._drag.x = ev.clientX; this._drag.y = ev.clientY;
        this.shaftView.offset_x += dx;
        this.shaftView.offset_y += dy;
        this.shaftRender();
      },
      shaftUp: function () { this.dragging = false; this._drag = null; },
      shaftFit: function () {
        this.measureView();
        this.shaftView.scale_factor = ShaftSVG.fitScaleFactor(this.shaftModel, this.shaftView);
        this.shaftView.offset_x = 0; this.shaftView.offset_y = 0;
        this.shaftRender();
      },
      shaftReset: function () {
        this.measureView();
        this.shaftView.scale_factor = ShaftSVG.DEFAULT_VIEW.scale_factor;
        this.shaftView.offset_x = 0; this.shaftView.offset_y = 0;
        this.shaftRender();
      },
      // ---------------- W4：疲劳系数页 ----------------
      syncFatigueSelection: function () {
        var rows = this.fatigueRows;
        if (!rows.length) { this.fatigueSel = null; return; }
        var exists = rows.some(function (r) { return r.key === this.fatigueSel; }, this);
        if (!exists) {
          // 默认选中最危险的那个（SF 最小；SF 为 inf 的排最后）
          var sorted = ShaftFatigue.sortRows(rows, "SF", 1);
          this.fatigueSel = sorted[0].key;
        }
      },
      fatigueSortBy: function (k) {
        if (this.fatigueSort.key === k) this.fatigueSort.dir = -this.fatigueSort.dir;
        else this.fatigueSort = { key: k, dir: (k === "label" || k === "type") ? 1 : 1 };
      },
      fatigueSelect: function (key) { this.fatigueSel = key; },
      sfCell: function (r, which) {
        var v = which === "SB" ? r.SB : r.SF;
        if (v === Infinity) return "sfinf";
        return (v !== null && v <= ShaftFatigue.SF_LIMIT) ? "sfbad" : "";
      },
      // ---------------- 图表 ----------------
      // 容器只在第 6 步存在（v-if），因此本方法必须做到三件事：
      //   ① 找不到容器 → 安静跳过（首屏 mount 时必然如此，**绝不能抛错**）；
      //   ② 容器换了（离开再回来，v-if 重建了 DOM）→ 先 dispose 旧的再 init；
      //   ③ 同一容器重复调用 → 幂等，不重复 init（echarts 会警告）。
      // 返回本次新建的图表数（便于自检/测试）。
      initCharts: function () {
        var self = this;
        if (!this.charts) this.charts = {};
        var made = 0;
        Object.keys(CHART_REF).forEach(function (k) {
          var el = self.$refs[CHART_REF[k]];
          if (!el) return;                                     // ← 未进入结果步：正常跳过
          var cur = self.charts[k], same = false;
          if (cur) {
            try { same = !cur.isDisposed() && cur.getDom() === el; } catch (e) { same = false; }
            if (same) return;
            try { cur.dispose(); } catch (e) { /* 旧实例已废：忽略 */ }
          }
          try { self.charts[k] = echarts.init(el); made++; }
          catch (e) { console.warn("图表 " + k + " 初始化失败（已跳过）：", e); }
        });
        return made;
      },
      renderCharts: function () {
        if (!this.result) return;
        this.initCharts();                     // 惰性：进入结果步容器才存在
        if (!this.charts) return;
        var opt = ShaftCharts.buildAll(this.result);
        var T = { textStyle: { color: getComputedStyle(document.body).color } };
        Object.keys(this.charts).forEach(function (k) {
          var c = this.charts[k];
          if (!c || !opt[k]) return;
          try { c.setOption(Object.assign(opt[k], T), true); }
          catch (e) { console.warn("图表 " + k + " 渲染失败（已跳过）：", e); }
        }, this);
      },
      resizeCharts: function () {
        if (!this.charts) return;
        Object.keys(this.charts).forEach(function (k) {
          var c = this.charts[k];
          if (!c) return;
          try { if (!c.isDisposed()) c.resize(); } catch (e) { /* 容器已卸载：忽略 */ }
        }, this);
      }
    }
  });

  function fmt(v, d) {
    if (v === null || v === undefined || v === "") return "-";
    if (typeof v === "string") return v;
    if (typeof v !== "number") return String(v);
    if (!isFinite(v)) return String(v);
    var s = v.toFixed(d === undefined ? 3 : d);
    return s.replace(/(\.\d*?)0+$/, "$1").replace(/\.$/, "");
  }
  function fmtSF(v) { return (v === "inf" || v === Infinity) ? "∞" : fmt(v, 3); }

  // mount() 返回根组件代理 —— 挂到 __din743 供端到端测试**只读**断言（门 53 用 vm.form 等）。
  // 交互一律走真实 DOM（点按钮/填输入框），这里只是"看得见状态"的窗口，不参与任何逻辑。
  var rootVm = app.mount("#app");
  window.__din743 = { fmt: fmt, fmtSF: fmtSF, sampleForm: sampleForm, vm: rootVm };
})();
