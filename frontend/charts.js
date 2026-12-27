(function (root, factory) {
  // 纯函数模块：输入 /api/calculate 响应，输出 ECharts option。
  // 不碰 DOM，所以 Node 里可直接 require 做「图表数值 == API 数值」一致性测试。
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.ShaftCharts = factory();
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  var COLORS = ["#4f8cff", "#ff8a5b", "#37d39b", "#c678dd", "#e5c07b"];

  function pairs(x, y) {
    var out = [];
    for (var i = 0; i < x.length; i++) out.push([x[i], (y && y[i] !== undefined) ? y[i] : null]);
    return out;
  }

  function baseAxis(xName, yName, unit) {
    return {
      grid: { left: 62, right: 24, top: 34, bottom: 46 },
      tooltip: { trigger: "axis", valueFormatter: function (v) { return v === null ? "-" : (+v).toPrecision(6); } },
      legend: { top: 2, textStyle: { fontSize: 11 } },
      toolbox: { right: 8, top: 0, feature: { saveAsImage: { title: "保存图片" }, dataZoom: {}, restore: {} } },
      dataZoom: [{ type: "inside" }, { type: "slider", height: 16, bottom: 6 }],
      xAxis: { type: "value", name: xName || "位置 (mm)", nameLocation: "middle", nameGap: 26,
               axisLine: { lineStyle: { color: "#8892a4" } }, splitLine: { show: false } },
      yAxis: { type: "value", name: (yName || "") + (unit ? " (" + unit + ")" : ""),
               nameTextStyle: { padding: [0, 0, 0, 34] }, scale: true,
               axisLine: { lineStyle: { color: "#8892a4" } },
               splitLine: { lineStyle: { color: "rgba(136,146,164,.18)" } } }
    };
  }

  function markerLines(markers) {
    if (!markers || !markers.length) return [];
    return [{
      silent: true,
      symbol: "none",
      lineStyle: { color: "#e5c07b", type: "dashed", width: 1, opacity: 0.75 },
      label: { formatter: "{b}", position: "insideEndTop", fontSize: 10, color: "#e5c07b" },
      data: markers.map(function (m) { return { xAxis: m.x, name: m.label }; })
    }];
  }

  function bending(payload) {
    var b = (payload.diagrams || {}).bending;
    if (!b || !b.x || !b.x.length) return null;
    var series = [
      { name: "Mxy (齿轮径向力)", key: "y_Mxy_Fr_dense", color: COLORS[0] },
      { name: "Mxz", key: "y_Mxz_Fr_dense", color: COLORS[1] },
      { name: "合成 M", key: "y_M_Fr_dense", color: COLORS[2] }
    ];
    var axes = baseAxis("位置 (mm)", "弯矩", b.unit);
    axes.series = series.map(function (s, i) {
      return { name: s.name, type: "line", showSymbol: false, sampling: "lttb",
               lineStyle: { width: i === 2 ? 2 : 1.2, color: s.color }, itemStyle: { color: s.color },
               data: pairs(b.x, b[s.key]) };
    });
    if (b.y_Mxy_ext_radial_dense && b.y_Mxy_ext_radial_dense.some(function (v) { return v; })) {
      axes.series.push({ name: "外部径向力", type: "line", showSymbol: false, sampling: "lttb",
        lineStyle: { width: 1.2, color: COLORS[3] }, itemStyle: { color: COLORS[3] },
        data: pairs(b.x, b.y_Mxy_ext_radial_dense) });
    }
    if (b.y_Mxy_B_ext_dense && b.y_Mxy_B_ext_dense.some(function (v) { return v; })) {
      axes.series.push({ name: "外部弯矩", type: "line", showSymbol: false, sampling: "lttb",
        lineStyle: { width: 1.2, color: COLORS[4] }, itemStyle: { color: COLORS[4] },
        data: pairs(b.x, b.y_Mxy_B_ext_dense) });
    }
    axes.series[axes.series.length - 1].markLine = { data: [], silent: true };
    axes.series[0].markLine = { silent: true,
      lineStyle: { color: "#e5c07b", type: "dashed", width: 1, opacity: 0.75 },
      label: { formatter: "{b}", position: "insideEndTop", fontSize: 10, color: "#e5c07b" },
      data: (b.markers || []).map(function (m) { return { xAxis: m.x, name: m.label }; }) };
    return axes;
  }

  function deflection(payload) {
    var d = (payload.diagrams || {}).deflection;
    if (!d || !d.x || !d.x.length) return null;
    var axes = baseAxis("位置 (mm)", "挠度", d.unit);
    var defs = [
      { name: "XY 平面", key: "xy_um", color: COLORS[0] },
      { name: "XZ 平面", key: "xz_um", color: COLORS[1] },
      { name: "合成", key: "total_um", color: COLORS[2] }
    ];
    axes.series = defs.map(function (s, i) {
      return { name: s.name, type: "line", showSymbol: false,
               lineStyle: { width: i === 2 ? 2 : 1.2, color: s.color }, itemStyle: { color: s.color },
               data: pairs(d.x, d[s.key]) };
    });
    axes.series[0].markLine = { silent: true,
      lineStyle: { color: "#e5c07b", type: "dashed", width: 1, opacity: 0.75 },
      label: { formatter: "{b}", position: "insideEndTop", fontSize: 10, color: "#e5c07b" },
      data: (d.markers || []).map(function (m) { return { xAxis: m.x, name: m.label }; }) };
    return axes;
  }

  function torque(payload) {
    // 优先用 diagrams.torque：它含跳变点左右极限（同 x 双点），能画出竖直跳变；
    // 退化时才用 results.torque_samples（101 点均匀采样，会把跳变画成斜线）。
    var d = (payload.diagrams || {}).torque;
    var t = (payload.results || {}).torque_samples;
    var src = (d && d.x && d.x.length) ? { x: d.x, y: d.y, markers: d.markers || [] }
            : (t && t.x && t.x.length) ? { x: t.x, y: t.y, markers: [] } : null;
    if (!src) return null;
    var axes = baseAxis("位置 (mm)", "扭矩", "N·m");
    axes.series = [{
      name: "扭矩 T", type: "line", showSymbol: false,
      // 注意：**不能**用 step:"middle" —— 原始 torque_func 的斜坡是线性的，
      // 阶梯渲染会把斜坡画成阶梯（W3 曾犯此错，用户人工核对时发现）。
      lineStyle: { width: 2, color: COLORS[2] }, itemStyle: { color: COLORS[2] },
      areaStyle: { opacity: 0.12, color: COLORS[2] },
      data: pairs(src.x, src.y)
    }];
    axes.series[0].markLine = { silent: true,
      lineStyle: { color: "#e5c07b", type: "dashed", width: 1, opacity: 0.75 },
      label: { formatter: "{b}", position: "insideEndTop", fontSize: 10, color: "#e5c07b" },
      data: src.markers.map(function (m) { return { xAxis: m.x, name: m.label }; }) };
    return axes;
  }

  function buildAll(payload) {
    return { bending: bending(payload), deflection: deflection(payload), torque: torque(payload) };
  }

  // 供一致性校验：把 option 里的每条 series 还原成 {name, data}
  function seriesData(option) {
    if (!option || !option.series) return [];
    return option.series.map(function (s) { return { name: s.name, data: s.data }; });
  }

  return { buildAll: buildAll, bending: bending, deflection: deflection,
           torque: torque, seriesData: seriesData, pairs: pairs };
});
