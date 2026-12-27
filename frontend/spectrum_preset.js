/* ============================================================================
 * spectrum_preset.js —— 载荷谱「分布型预设」生成器（仿 KISSsoft「定义载荷谱」）
 * ----------------------------------------------------------------------------
 * ⚠️ 纯函数模块，**不碰 DOM**：这样门 30（tests/test_kissoft_spectrum_preset.js）
 *    可以在 node 里直接加载**同一份源码**做外部金标对拍，不必复制一份逻辑。
 *
 * 规则来源：用户提供的 KISSsoft 对话框参考表三张（二项分布 p=5/6、p=1/2、p=1/3），
 * 由本项目**逐位反解**得出（三张表 × 8 级 = 24 个载荷级，载荷比与功率列全部逐位对上）：
 *
 *   · 级数 N = 8（固定，三张表都是 8 级）
 *   · 基准步长 Δ = 0.15·(1 − p)                       ← p 只进这一个地方
 *   · 自顶向下各级步长 = Δ × [1/3, 2/3, 5/6, 1, 1, 1, 1]   ← 与 p 无关（三表同）
 *   · 载荷比 L_k = 1 − Σ(前面各级步长)，**再按 KISSsoft 的显示口径
 *     ×100 四舍五入到 0.1%**（例：0.5625 → 56.3% → 0.563；0.8625 → 86.3% → 0.863）
 *   · 频率列 = [0.0002, 0.0016, 0.028, 0.272, 2.0, 9.2, 28.0, 60.4982] %
 *     **与 p 完全无关** —— 三张表的频率列逐位相同，这是反解里最强的证据；
 *     同时也说明频率列**独立于载荷级**（下四级步长相同、频率却差 30 倍）。
 *   · 转速 = 恒定（KISSsoft 表里 8 级转速全等于基准，故分箱不写 speed_rpm）
 *
 * 指数分布（2026-10-01 用户给出 p=2/3 参考表，8 级同样逐位命中）：
 *   · 级数 N = 8，**等步长** s = (1 − p)/8（p=2/3 → 1/24）
 *     载荷比 L_k = 1 − (k−1)·s，同样 ×100 四舍五入到 0.1%
 *   · 频率列 = [0.0002, 0.001, 0.0064, 0.034, 0.2, 1.1, 6.16, 92.4984] %（另一条固定列）
 *
 * ★ **两族共用一个「总展宽」常数**：载荷比的下界都满足 `1 − L_min = 0.875·(1 − p)`
 *   （二项：5.8333 × 0.15(1−p)；指数：7 × (1−p)/8）。两个分布**独立**反解出来
 *   却撞上同一个 0.875 = 7/8 —— 这是本条规则最硬的外部印证。
 *   ⚠️ 指数的频率列是否随 p 变，目前只有 p=2/3 一张表、**未验证**；按二项已证实的机制
 *      （分布类型定频率列、p 只缩载荷）实现为固定列，待第二张指数表确认。
 *
 * 口径说明：KISSsoft 用**精确 SI 换算** T = 60000·P/(2π·n)（= 9549.2966·P/n，
 * 7.5 kW & 53.7 r/min → 1333.7006 N·m；不是四舍五入的 9549.3，那会给 1333.7011），
 * 本项目用国标 9550·P/n（→ 1333.7989，差 0.007%）。谱只取**无量纲载荷比**，
 * 所以这个常数差异不进我们的模型；对拍时按 KISSsoft 常数复算功率即可（见门 30）。
 *
 * 三个分布型的落地状态：
 *   · 单级应力   → 1 箱（载荷比 1.0、全部循环）—— 用户 2026-10-01 拍板
 *   · 二项分布   → 8 箱，规则如上（p ∈ 1/1 … 0/1；p=1/1 时 Δ=0 退化 → 合成 1 箱）
 *   · 指数分布   → 8 箱，规则如上（同为 8 级；p=1/1 时同样退化 → 合成 1 箱）
 * ==========================================================================*/
var SpectrumDist = (function () {
  "use strict";

  // ---- 反解出来的常数（改任何一个都必须同步改门 30 的金标） ----
  var FREQ_PCT   = [0.0002, 0.0016, 0.028, 0.272, 2.0, 9.2, 28.0, 60.4982]; // % 二项固定列
  var STEP_K     = [1 / 3, 2 / 3, 5 / 6, 1.0, 1.0, 1.0, 1.0];               // 自顶向下
  var DELTA0     = 0.15;                                                    // Δ = DELTA0·(1−p)
  var FREQ_PCT_EX = [0.0002, 0.001, 0.0064, 0.034, 0.2, 1.1, 6.16, 92.4984]; // % 指数固定列
  var EXP_STEP0  = 1 / 8;                                                   // s = EXP_STEP0·(1−p)
  var N_LEVELS   = 8;                                                       // 固定 8 级

  // ---- 分布类型（下拉 1）→ p 选项（下拉 2） ----
  var P_OPTIONS = ["1/1", "5/6", "2/3", "1/2", "1/3", "1/6", "0/1"];
  var MODES = [
    { key: "single",      label: "单级应力（全部循环在最大载荷）", p: null, defaultP: null,
      hint: "1 箱：载荷比 1.0、时间/事件占比 100%" },
    { key: "binomial",    label: "二项分布（KISSsoft 式 8 级）", p: P_OPTIONS, defaultP: "1/2",
      hint: "8 级；Δ = 0.15·(1−p)，顶部三级步长压小（1/3、2/3、5/6 倍）。p=1/2 已与 KISSsoft 对账" },
    { key: "exponential", label: "指数分布（KISSsoft 式 8 级等步长）", p: P_OPTIONS, defaultP: "2/3",
      hint: "8 级等步长 (1−p)/8。p=2/3 已与 KISSsoft 对账（其它 p 按同一固定频率列外推）" }
  ];

  // "5/6" → 5/6；非法返回 NaN
  function parseP(s) {
    if (typeof s === "number") return s;
    var m = /^\s*(\d+(?:\.\d+)?)\s*\/\s*(\d+(?:\.\d+)?)\s*$/.exec(String(s || ""));
    if (m) { var b = parseFloat(m[2]); return b ? parseFloat(m[1]) / b : NaN; }
    var v = parseFloat(s);
    return isFinite(v) ? v : NaN;
  }

  // KISSsoft 显示口径：×100 → 四舍五入到 0.1% → /100（**半进位**，与 KISSsoft 一致）
  //   ⚠️ 必须带 1e-7 容差，否则 IEEE754 会把半值判低：
  //      0.8625 存成 0.8624999999999999，*1000 = 862.4999999999999 → Math.round → 862
  //      ⇒ 得 0.862，而 KISSsoft 是 0.863（表里功率 6.4725 = 0.863×7.5 而不是 6.46875）。
  //      这个坑是门 30 的 A/B 两组断言**当场抓出来**的，不是事后想到的。
  function snap01(x) { return Math.round(x * 1000 + 1e-7) / 1000; }

  // 二项分布各级载荷比（对 T_max 的无量纲比）。p ∈ (0, 1]
  function binomialLevels(p) {
    var d = DELTA0 * (1 - p), t = 1.0, raw = [], i;
    for (i = 0; i < N_LEVELS; i++) {
      raw.push(t);                                  // 先攒**未取整**的原始值
      if (i < N_LEVELS - 1) t -= d * STEP_K[i];     // 累积必须用未取整值（与 KISSsoft 一致）
    }
    return raw.map(snap01);
  }

  // 指数分布各级载荷比：**等步长** s = (1−p)/8（p=2/3 → 1/24）
  //   8 级平分总展宽 0.875·(1−p) —— 与二项分布撞上同一个 0.875 常数（见文件头注）
  function exponentialLevels(p) {
    var s = EXP_STEP0 * (1 - p), raw = [], i;
    for (i = 0; i < N_LEVELS; i++) raw.push(1 - i * s);
    return raw.map(snap01);
  }

  // 载荷级分派：分布类型决定用哪一族公式
  function levels(modeKey, p) {
    return (modeKey === "exponential") ? exponentialLevels(p) : binomialLevels(p);
  }

  // 分布类型 → 频率列（%）：**分布类型定频率列、p 只缩载荷**（二项已由 3 张表证实）
  function freqColumn(modeKey) {
    return (modeKey === "exponential") ? FREQ_PCT_EX : FREQ_PCT;
  }

  // 频率（%）→ 占比（0~1），用于 time_share / event_share
  function shares(modeKey) {
    return freqColumn(modeKey).map(function (f) { return f / 100; });
  }

  // 一个箱的骨架（键与 index.html 的分箱表 + payload() 的 binNum 一致）
  function mkBin(label, trigger, L, share) {
    return {
      label: label, trigger: trigger,
      k_torque: L, k_force: L, k_axial: L,      // KISSsoft 整级缩放载荷（功率/扭矩同缩、转速不变）
      speed_rpm: null,                          // null = 用基准转速
      time_share: share, event_share: share,    // 两条循环体系写同一条频率（KISSsoft 只有一个频率列）
      hours: null, events: null, cycles_bending: null, cycles_torsion: null
    };
  }

  var TAG = { binomial: "二项", exponential: "指数" };

  // 生成分箱。返回数组；不支持的分布/非法 p 返回 null（调用方负责提示，不许静默无操作）
  function buildBins(modeKey, pLabel) {
    if (modeKey === "single") {
      return [mkBin("单级应力", "全部循环在最大载荷", 1.0, 1.0)];
    }
    var tag = TAG[modeKey];
    if (!tag) return null;                       // 未知分布类型

    var p = parseP(pLabel);
    if (!(p > 0 && p <= 1)) return null;
    var lv = levels(modeKey, p), sh = shares(modeKey);
    // p = 1/1 → 步长 0 → 8 级全为 1.0，退化：合并成 1 箱更干净（数值等价，行数不虚）
    if (lv[N_LEVELS - 1] === 1.0) {
      return [mkBin(tag + " p=1/1 · 退化单箱", "全部循环在最大载荷", 1.0, 1.0)];
    }
    return lv.map(function (L, i) {
      return mkBin(tag + " p=" + pLabel + " · 第" + (i + 1) + "级",
                   "载荷比 " + L.toFixed(3), L, sh[i]);
    });
  }

  return {
    MODES: MODES,
    P_OPTIONS: P_OPTIONS,
    FREQ_PCT: FREQ_PCT,
    FREQ_PCT_EX: FREQ_PCT_EX,
    STEP_K: STEP_K,
    DELTA0: DELTA0,
    EXP_STEP0: EXP_STEP0,
    N_LEVELS: N_LEVELS,
    parseP: parseP,
    binomialLevels: binomialLevels,
    exponentialLevels: exponentialLevels,
    levels: levels,
    freqColumn: freqColumn,
    shares: shares,
    buildBins: buildBins
  };
})();
