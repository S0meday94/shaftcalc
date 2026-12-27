/* DIN743 轴校核 · Web —— 疲劳系数页（W4）
 *
 * 纯函数模块（可在 Node 里 require，见 tests/test_w4_fatigue.js）：
 *   1. 位置清单（排序规则：SF 升序、inf 排最后）；
 *   2. 单个位置的**分组明细**（截面属性 / 应力值 / 材料属性 / 计算系数）。
 *
 * 上：快速浏览（位置 / 位置mm / SF / SB / 类型，按 SF 升序）
 * 下：点某位置 → 该位置的四组参数明细
 * 本模块的字段名/中文名/单位**照搬桌面版表头映射**（字段名一字不改），
 * 所以 Web 表格里出现的每一项都能在桌面版找到同名项。
 *
 * 两处**有意的显示差异**（都在 docs/W4_*_实施记录.md 里登记）：
 *   a) 桌面版对"该缺口路径未计算"的字段显示 0.0000（Qt 表格 .get(k, 0.0)）；
 *      Web 显示 "—"，避免把"未计算"伪装成"等于 0"的假数据。
 *   b) 桌面版明细表里没有 SF/SB（只在上面快速浏览里），Web 在明细卡顶上补
 *      一行 SF/SB 作为标题数字 —— 纯显示，不参与计算。
 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.ShaftFatigue = factory();
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  /* ------------------------------------------------------- 字段映射（照搬桌面版） */
  var GEOMETRY_BASE = [
    { k: "position", name: "位置", code: "position", unit: "mm" },
    { k: "diameter", name: "截面直径", code: "diameter", unit: "mm" },
    { k: "area", name: "截面面积", code: "A", unit: "mm²" },
    { k: "bending_section_modulus", name: "抗弯截面系数", code: "W", unit: "mm³" },
    { k: "torsion_section_modulus", name: "抗扭截面系数", code: "Wp", unit: "mm³" },
    { k: "surface_roughness", name: "表面粗糙度", code: "Rz", unit: "μm" }
  ];

  var GEOMETRY_EXTRA = [
    { match: "undercut_", fields: [
      { k: "d_large", name: "大直径", code: "d_large", unit: "mm" },
      { k: "d_small", name: "小直径", code: "d_small", unit: "mm" },
      { k: "r", name: "圆角半径", code: "r", unit: "mm" },
      { k: "t", name: "总深度", code: "t", unit: "mm" }] },
    { match: "splined_key_", fields: [
      { k: "splined_key_d", name: "花键小径", code: "d_splined", unit: "mm" },
      { k: "splined_key_z", name: "花键齿数", code: "z", unit: "" },
      { k: "splined_key_b", name: "花键齿宽", code: "b", unit: "mm" }] },
    { match: "transverse_hole", fields: [
      // 桌面版：优先用 r*2（用户输入的销孔直径），没有 r 才退回 hole_diameter
      { k: "hole_diameter", name: "销孔直径", code: "d_hole", unit: "mm", derived: "from_r" }] },
    { match: "v_notch", fields: [
      { k: "d_large", name: "大直径", code: "d_large", unit: "mm" },
      { k: "d_small", name: "小直径", code: "d_small", unit: "mm" },
      { k: "t", name: "缺口深度", code: "t", unit: "mm" }] },
    { match: "u_notch", fields: [
      { k: "d_large", name: "大直径", code: "d_large", unit: "mm" },
      { k: "d_small", name: "小直径", code: "d_small", unit: "mm" },
      { k: "r", name: "圆角半径", code: "r", unit: "mm" },
      { k: "t", name: "缺口深度", code: "t", unit: "mm" }] },
    { match: "rect_notch", fields: [
      { k: "d_large", name: "大直径", code: "d_large", unit: "mm" },
      { k: "d_small", name: "小直径", code: "d_small", unit: "mm" },
      { k: "rect_notch_t", name: "缺口深度", code: "t", unit: "mm" },
      { k: "rect_notch_m", name: "缺口宽度", code: "m", unit: "mm" },
      { k: "rect_notch_r", name: "圆角半径", code: "r", unit: "mm" }] }
  ];

  /* 应力值：取自 safety_factors[pos].stress_at_position（桌面版同源） */
  var STRESS_FIELDS = [
    { k: "sigma_zdm", name: "拉压平均应力", code: "σ_zdm", unit: "MPa" },
    { k: "sigma_zda", name: "拉压应力幅值", code: "σ_zda", unit: "MPa" },
    { k: "sigma_zdmax", name: "拉压最大应力", code: "σ_zdmax", unit: "MPa" },
    { k: "sigma_bm", name: "弯曲平均应力", code: "σ_bm", unit: "MPa" },
    { k: "sigma_ba", name: "弯曲应力幅值", code: "σ_ba", unit: "MPa" },
    { k: "sigma_bmax", name: "弯曲最大应力", code: "σ_bmax", unit: "MPa" },
    { k: "tau_tm", name: "扭转平均应力", code: "τ_tm", unit: "MPa" },
    { k: "tau_ta", name: "扭转应力幅值", code: "τ_ta", unit: "MPa" },
    { k: "tau_tmax", name: "扭转最大应力", code: "τ_tmax", unit: "MPa" }
  ];

  var MATERIAL_FIELDS = [
    { k: "sigma_B_d", name: "抗拉强度", code: "σ_B_d", unit: "MPa" },
    { k: "sigma_S_d", name: "屈服强度", code: "σ_S_d", unit: "MPa" },
    { k: "sigma_zdWK_dB", name: "拉压疲劳极限", code: "σ_zdWK_dB", unit: "MPa" },
    { k: "sigma_bWK_dB", name: "弯曲疲劳极限", code: "σ_bWK_dB", unit: "MPa" },
    { k: "tau_tWK_dB", name: "扭转疲劳极限", code: "τ_tWK_dB", unit: "MPa" },
    { k: "sigma_zdWK", name: "拉压疲劳极限", code: "σ_zdWK", unit: "MPa" },
    { k: "sigma_bWK", name: "弯曲疲劳极限", code: "σ_bWK", unit: "MPa" },
    { k: "tau_tWK", name: "扭转疲劳极限", code: "τ_tWK", unit: "MPa" },
    { k: "sigma_zdADK", name: "拉压许用应力幅", code: "σ_zdADK", unit: "MPa" },
    { k: "sigma_bADK", name: "弯曲许用应力幅", code: "σ_bADK", unit: "MPa" },
    { k: "tau_tADK", name: "扭转许用应力幅", code: "τ_tADK", unit: "MPa" },
    { k: "sigma_zdFK", name: "拉压屈服极限", code: "σ_zdFK", unit: "MPa" },
    { k: "sigma_bFK", name: "弯曲屈服极限", code: "σ_bFK", unit: "MPa" },
    { k: "tau_tFK", name: "扭转屈服极限", code: "τ_tFK", unit: "MPa" }
  ];

  var COEFFICIENT_FIELDS = [
    { k: "K_sigma_zd", name: "拉压总影响系数", code: "K_σ_zd", unit: "" },
    { k: "K_sigma_b", name: "弯曲总影响系数", code: "K_σ_b", unit: "" },
    { k: "K_tau", name: "扭转总影响系数", code: "K_τ", unit: "" },
    { k: "K1_d_eff_sigma_B", name: "抗拉强度尺寸系数", code: "K1_d_σ_B", unit: "" },
    { k: "K1_d_eff_sigma_S", name: "屈服强度尺寸系数", code: "K1_d_σ_S", unit: "" },
    { k: "beta_sigma_zd", name: "拉压缺口影响系数", code: "β_σ_zd", unit: "" },
    { k: "beta_sigma_b", name: "弯曲缺口影响系数", code: "β_σ_b", unit: "" },
    { k: "beta_tau", name: "扭转缺口影响系数", code: "β_τ", unit: "" },
    { k: "K3_d_zd", name: "拉压几何尺寸影响系数", code: "K3_d_zd", unit: "" },
    { k: "K3_d_b", name: "弯曲几何尺寸影响系数", code: "K3_d_b", unit: "" },
    { k: "K3_d_t", name: "扭转几何尺寸影响系数", code: "K3_d_t", unit: "" },
    { k: "K3_dBK_zd", name: "拉压参考直径影响系数", code: "K3_dBK_zd", unit: "" },
    { k: "K3_dBK_b", name: "弯曲参考直径影响系数", code: "K3_dBK_b", unit: "" },
    { k: "K3_dBK_t", name: "扭转参考直径影响系数", code: "K3_dBK_t", unit: "" },
    { k: "K2_d_zd", name: "拉压几何尺寸系数", code: "K2_d_zd", unit: "" },
    { k: "K2_d_b", name: "弯曲几何尺寸系数", code: "K2_d_b", unit: "" },
    { k: "K2_d_tau", name: "扭转几何尺寸系数", code: "K2_d_τ", unit: "" },
    { k: "KF_sigma", name: "表面粗糙度系数", code: "KF_σ", unit: "" },
    { k: "KF_tau", name: "扭转表面粗糙度系数", code: "KF_τ", unit: "" },
    { k: "KV", name: "表面增强系数", code: "KV", unit: "" },
    { k: "psi_zd_sigma_K", name: "拉压应力敏感度", code: "ψ_σ_zd", unit: "" },
    { k: "psi_b_sigma_K", name: "弯曲应力敏感度", code: "ψ_σ_b", unit: "" },
    { k: "psi_tau_t_K", name: "扭转应力敏感度", code: "ψ_τ", unit: "" },
    { k: "K2F_zd", name: "拉压静态缺口敏感系数", code: "K2F_zd", unit: "" },
    { k: "K2F_b", name: "弯曲静态缺口敏感系数", code: "K2F_b", unit: "" },
    { k: "K2F_tau", name: "扭转静态缺口敏感系数", code: "K2F_τ", unit: "" },
    { k: "gamaF_zd", name: "拉压提高系数", code: "γF_zd", unit: "" },
    { k: "gamaF_b", name: "弯曲提高系数", code: "γF_b", unit: "" },
    { k: "gamaF_tau", name: "扭转提高系数", code: "γF_τ", unit: "" }
  ];

  /* --------------------------------------------------------------- 位置命名 */
  var TYPE_MAP = [
    ["undercut_", "Undercut"],
    ["parallel_key_", "Parallel key ends"],
    ["splined_key_", "Splined key ends"],
    ["u_notch", "U_notch"],
    ["v_notch", "V_notch"],
    ["rect_notch", "Rectangle_notch"],
    ["transverse_hole", "Transverse_hole"]
  ];

  function typeOf(key) {
    for (var i = 0; i < TYPE_MAP.length; i++) {
      if (key.indexOf(TYPE_MAP[i][0]) === 0 || key === TYPE_MAP[i][0]) return TYPE_MAP[i][1];
    }
    return "Others";
  }

  /* 与桌面版 _update_quick_view 的命名规则一致 */
  function labelOf(key) {
    if (key.indexOf("parallel_key_") === 0) {
      var parts = key.split("_");
      if (parts.length >= 4) return parts[2] + parts[3];
      return key.replace(/_/g, "");
    }
    if (key === "u_notch") return "U形缺口";
    if (key === "transverse_hole") return "横向销孔";
    return key.replace(/_/g, "");
  }

  /* --------------------------------------------------------------- 数值处理 */
  function isInf(v) { return v === "inf" || v === Infinity || v === "-inf" || v === -Infinity; }
  function numOrNull(v) {
    if (v === null || v === undefined || v === "" || isInf(v)) return null;
    var n = typeof v === "number" ? v : parseFloat(v);
    return (typeof n === "number" && isFinite(n)) ? n : null;
  }
  function display(v, digits) {
    if (v === null || v === undefined || v === "") return "—";
    if (isInf(v)) return "∞";
    if (typeof v === "boolean") return v ? "是" : "否";
    if (typeof v === "string") return v;
    var n = numOrNull(v);
    if (n === null) return String(v);
    return String(parseFloat(n.toFixed(digits === undefined ? 4 : digits)));
  }

  var SF_LIMIT = 1.2;   // 桌面版：SF > 1.2 视为安全

  /* --------------------------------------------------------------- 位置清单 */
  function buildRows(payload) {
    var sf = (payload || {}).safety_factors || {};
    return Object.keys(sf).map(function (key) {
      var d = sf[key] || {};
      return {
        key: key,
        label: labelOf(key),
        type: typeOf(key),
        position: numOrNull(d.position),
        diameter: numOrNull(d.diameter),
        SF: isInf(d.SF) ? Infinity : numOrNull(d.SF),
        SB: isInf(d.SB) ? Infinity : numOrNull(d.SB),
        SF_display: display(d.SF, 2),
        SB_display: display(d.SB, 2),
        unsafe: (numOrNull(d.SF) !== null && numOrNull(d.SF) <= SF_LIMIT)
      };
    });
  }

  /* 排序：默认 SF 升序；inf / 缺值一律排最后；同值时按坐标升序（稳定可分） */
  function sortRows(rows, key, dir) {
    var k = key || "SF", d = dir === -1 ? -1 : 1;
    var sorted = rows.slice().sort(function (a, b) {
      var va = a[k], vb = b[k];
      if (typeof va === "string" || typeof vb === "string") {
        return String(va).localeCompare(String(vb), "zh-Hans-CN") * d;
      }
      var na = (va === null || va === undefined) ? Number.POSITIVE_INFINITY : va;
      var nb = (vb === null || vb === undefined) ? Number.POSITIVE_INFINITY : vb;
      if (na === nb) return (a.position || 0) - (b.position || 0);
      return (na < nb ? -1 : 1) * d;
    });
    return sorted;
  }

  /* --------------------------------------------------------------- 明细分组 */
  /* "派生字段"：数据里不存同名键，由前端当场算出来的。
     目前只有一个：横向销孔的销孔直径 = 半径 r × 2（响应里没有 hole_diameter
     这个键）。测试据此不对它要求"必须出现在响应里"。 */
  function derivedKeys() {
    var out = [];
    GEOMETRY_EXTRA.forEach(function (g) {
      g.fields.forEach(function (f) { if (f.derived) out.push(f.k); });
    });
    GEOMETRY_BASE.forEach(function (f) { if (f.derived) out.push(f.k); });
    return out;
  }

  function sectionsFor(key) {
    var extra = [];
    GEOMETRY_EXTRA.forEach(function (g) {
      if (key.indexOf(g.match) === 0 || key === g.match) extra = g.fields;
    });
    return [
      { key: "geometry", title: "截面属性", fields: GEOMETRY_BASE.concat(extra) },
      { key: "stress", title: "应力值", fields: STRESS_FIELDS },
      { key: "material", title: "材料属性", fields: MATERIAL_FIELDS },
      { key: "coefficients", title: "计算系数", fields: COEFFICIENT_FIELDS }
    ];
  }

  /* 返回 {key, label, type, SF_display, SB_display, unsafe, groups:[{title, rows:[{name,code,value,unit,missing}]}]} */
  function detail(payload, key) {
    var sf = ((payload || {}).safety_factors || {})[key];
    if (!sf) return null;
    var stress = sf.stress_at_position || {};
    var groups = sectionsFor(key).map(function (sec) {
      return {
        key: sec.key, title: sec.title,
        rows: sec.fields.map(function (f) {
          var src = sec.key === "stress" ? stress : sf;
          var raw = src[f.k];
          // 横向销孔：桌面版优先用 r*2 作为销孔直径
          if (f.derived === "from_r" && numOrNull(sf.r) !== null) raw = numOrNull(sf.r) * 2;
          var present = (raw !== undefined && raw !== null);
          return { name: f.name, code: f.code, unit: f.unit,
                   value: present ? display(raw, 4) : "—", missing: !present };
        })
      };
    });
    return {
      key: key, label: labelOf(key), type: typeOf(key),
      position: numOrNull(sf.position), diameter: numOrNull(sf.diameter),
      SF_display: display(sf.SF, 2), SB_display: display(sf.SB, 2),
      unsafe: (numOrNull(sf.SF) !== null && numOrNull(sf.SF) <= SF_LIMIT),
      groups: groups
    };
  }

  return {
    SF_LIMIT: SF_LIMIT, TYPE_MAP: TYPE_MAP,
    GEOMETRY_BASE: GEOMETRY_BASE, GEOMETRY_EXTRA: GEOMETRY_EXTRA,
    STRESS_FIELDS: STRESS_FIELDS, MATERIAL_FIELDS: MATERIAL_FIELDS,
    COEFFICIENT_FIELDS: COEFFICIENT_FIELDS,
    derivedKeys: derivedKeys,
    typeOf: typeOf, labelOf: labelOf, isInf: isInf, display: display,
    buildRows: buildRows, sortRows: sortRows, sectionsFor: sectionsFor, detail: detail
  };
});
