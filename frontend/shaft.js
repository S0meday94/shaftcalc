/* DIN743 轴校核 · Web —— 轴图（W4）
 *
 * 纯函数模块：输入 /api/calculate 响应 + 视口，输出**几何描述**（shape 列表）；
 * 不碰 DOM，因此可在 Node 里直接 require 做几何一致性测试
 * （见 tests/test_w4_shaft.js）。
 *
 * 布局公式：
 *     plot_w   = width  - margin_left - margin_right          (边上留白 60/30)
 *     plot_h   = height - margin_top  - margin_bottom         (上下留白 30/80)
 *     scale    = min(plot_w/(L*1.1), plot_h/(D*1.2))
 *     origin_x = width/2  - L*scale*scale_factor/2 + offset_x
 *     origin_y = height/2 + offset_y
 *     像素映射  px(x) = origin_x + x * scale * scale_factor
 *
 * 桌面版的既有行为，本模块**照旧复刻**（不擅自"修正"，理由见 docs/W4_*_实施记录.md）：
 *   1. 轴承方块高 100mm、齿轮方块直径 200mm 是桌面版**硬编码的绘制尺寸**，不是真实几何；
 *   2. 齿轮方块**以用户输入的齿轮中点为中心**，宽度 = 齿宽 b（齿轮体 = 中点 ∓ b/2）。
 *      2026-10-01 两次修正：① 原实现按"右边界对齐 o_gear_force"画，把合力点当成右端面
 *      → 方块整体左移 b/2；② 输入字段口径由"齿轮右端面"改为"齿轮中点"，此时
 *      o_gear_force == position，方块中心 == 你输入的数字（与桌面版一致）；
 *   3. 轴向力箭头的作用点固定在坐标原点，方向由 Ext_force_axial 正负决定，
 *      轴下方标注的是**力值**（原始 pos_params 把力值存进了 o_Ext_force_axial，属既有口径）;
 *   4. 尺寸线的 y 坐标随 scale_factor 变化，所以缩放放大后尺寸线会移出画面。
 *
 * 与桌面版**唯一的有意差别**：视口尺寸与默认缩放（桌面版 setScale() 写的是 self.scale，
 * 而绘制只读 self.scale_factor —— 那是一次无效调用，实际永远是 0.5；Web 版取 0.6 并
 * 提供"适应宽度/重置"）。
 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.ShaftSVG = factory();
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  var MARGIN_LEFT = 60, MARGIN_RIGHT = 30, MARGIN_TOP = 30, MARGIN_BOTTOM = 80;
  var BEARING_DRAW_HEIGHT = 100.0;    // 桌面版硬编码
  var GEAR_DRAW_DIAMETER = 200.0;     // 桌面版硬编码
  // 键带（键/花键传递区间）的绘制高度：桌面版**没有**这个图形，属 Web 版新增
  // （P4c 轴图多元件）。只在多元件/声明了连接时出现，故不影响与桌面版的对齐。
  var KEY_DRAW_HEIGHT = 120.0;
  var SCALE_MIN = 0.1, SCALE_MAX = 10.0;
  var ZOOM_STEP = 1.1;                // 桌面版滚轮系数

  var DEFAULT_VIEW = {
    // scale_factor 取 0.5：桌面版 __init__ 就是 0.5，而 mainwindow 里那句
    // setScale(0.7) 写的是 self.scale（绘制只读 self.scale_factor）→ 无效调用，
    // 所以桌面版实际一直用 0.5。这里与它一致。
    width: 1000, height: 360, scale_factor: 0.5, offset_x: 0, offset_y: 0
  };
  // 尺寸线之上的标注需要的高度：尺寸线 15px + 文字 10px + 顶部留 12px
  var TOP_ROOM = 15 + 10 + 12;

  var PALETTE = {
    light: {
      axis: "#000000", stroke: "#000000", text: "#000000", dim: "#555555",
      shaft: "rgb(180,180,180)", bearing: "rgba(255,220,0,0.47)", bearingLine: "#000000",
      gear: "rgba(100,200,100,0.47)", gearLine: "#000000",
      key: "rgba(90,160,255,0.30)", keyLine: "#1a4fbf",
      radial: "#0000ff", moment: "#800080", axial: "#ffa500"
    },
    dark: {
      axis: "#8892a4", stroke: "#dbe3ef", text: "#dbe3ef", dim: "#8892a4",
      shaft: "#46536b", bearing: "rgba(255,220,0,0.30)", bearingLine: "#e5c07b",
      gear: "rgba(100,200,100,0.26)", gearLine: "#7fd18a",
      key: "rgba(90,160,255,0.22)", keyLine: "#5b9bff",
      radial: "#5b9bff", moment: "#c678dd", axial: "#ffa64d"
    }
  };

  function palette(theme) { return PALETTE[theme === "light" ? "light" : "dark"]; }

  function num(v) {
    var n = typeof v === "number" ? v : parseFloat(v);
    return (typeof n === "number" && isFinite(n)) ? n : null;
  }
  function fmt2(v) { return (num(v) === null) ? "-" : num(v).toFixed(2); }
  function scaleStep(current, dir) {
    var s = current * (dir > 0 ? ZOOM_STEP : 1 / ZOOM_STEP);
    return Math.max(SCALE_MIN, Math.min(s, SCALE_MAX));
  }

  /* ------------------------------------------------------------------ 模型 */
  /* 轴图需要的量**全部取自 API 已金标验证的 results 标量/数组**，前端不做换算。 */
  function buildModel(payload) {
    var r = (payload || {}).results || {};
    var segments = (r.shaft_segments || []).map(function (s) {
      return { length: num(s.length), diameter: num(s.diameter) };
    }).filter(function (s) { return s.length > 0 && s.diameter > 0; });

    var total = 0, maxD = 0, cum = [0];
    segments.forEach(function (s) {
      total += s.length;
      if (s.diameter > maxD) maxD = s.diameter;
      cum.push(cum[cum.length - 1] + s.length);
    });

    /* 齿轮（P4c：可多只）。优先用 `results.gears_info`（多元件时后端才给），
       否则退回单齿轮的 `gear_info` + o_gear_force —— 单齿轮时两者同值，
       所以画出来与改动前**完全一致**（W4 冻结金标是护栏）。 */
    var gears = [];
    function pushGear(x, width, name, start, end) {
      if (x === null || width === null || !(width > 0)) return;
      gears.push({ x: x, width: width, diameter: GEAR_DRAW_DIAMETER,
                   start: start, end: end, name: name || "" });
    }
    var gi = r.gears_info;
    if (Array.isArray(gi) && gi.length) {
      gi.forEach(function (g, i) {
        pushGear(num(g.pos), num(g.width), g.name || ("齿轮" + (i + 1)),
                 num(g.start), num(g.end));
      });
    } else {
      var gearInfo = r.gear_info || {};
      var gearWidth = num(gearInfo.width);
      if (gearWidth === null) gearWidth = num(r.gear_b);
      pushGear(num(r.o_gear_force), gearWidth, "", num(gearInfo.start), num(gearInfo.end));
    }

    /* 键带（P4c）：`results.torque_elements` 里**非齿轮**的传递元件。
       只画不与齿轮带重合的那些 —— 与齿轮带重合的（齿轮座上的键）已并入齿轮方块，
       再画一遍就是同一个区间画两次。 */
    var keys = [];
    (r.torque_elements || []).forEach(function (e) {
      if (!e || e.kind === "gear") return;
      var s = num(e.start), t = num(e.end);
      if (s === null || t === null || !(t > s)) return;
      keys.push({ name: e.name || "键", x: num(e.pos), start: s, end: t,
                  role: e.role || "", torque: num(e.torque) });
    });

    var bearings = [
      { side: "DE", x: num(r.o_DE_bearing_mid), T: num(r.DE_bearing_T), height: BEARING_DRAW_HEIGHT },
      { side: "NDE", x: num(r.o_NDE_bearing_mid), T: num(r.NDE_bearing_T), height: BEARING_DRAW_HEIGHT }
    ].filter(function (b) { return b.x !== null && b.T !== null && b.T > 0; });

    return {
      segments: segments,
      cumulative: cum,
      total_length: total,
      max_diameter: maxD,
      bearings: bearings,
      gear: gears[0] || null,   // 兼容：老调用方只看第 1 只
      gears: gears,
      keys: keys,
      loads: {
        radial_pos: num(r.o_Ext_force_radial), radial_value: num(r.Ext_force_radial),
        moment_pos: num(r.o_Ext_bending), moment_value: num(r.Ext_bending),
        axial: num(r.Ext_force_axial),
        // 设备形状：与桌面版 pos_params 同口径（力值 >0 / !=0 才画）
        draw_radial: (num(r.o_Ext_force_radial) || 0) > 0,
        draw_moment: (num(r.o_Ext_bending) || 0) > 0,
        draw_axial: (num(r.Ext_force_axial) || 0) !== 0
      }
    };
  }

  /* --------------------------------------------------------------- 视口/框架 */
  function normalizeView(view) {
    var v = {};
    v.width = num((view || {}).width); if (v.width === null || v.width <= 0) v.width = DEFAULT_VIEW.width;
    v.height = num((view || {}).height); if (v.height === null || v.height <= 0) v.height = DEFAULT_VIEW.height;
    v.scale_factor = num((view || {}).scale_factor);
    if (v.scale_factor === null || v.scale_factor <= 0) v.scale_factor = DEFAULT_VIEW.scale_factor;
    v.scale_factor = Math.max(SCALE_MIN, Math.min(v.scale_factor, SCALE_MAX));
    v.offset_x = num((view || {}).offset_x) || 0;
    v.offset_y = num((view || {}).offset_y) || 0;
    v.margin_left = MARGIN_LEFT; v.margin_right = MARGIN_RIGHT;
    v.margin_top = MARGIN_TOP; v.margin_bottom = MARGIN_BOTTOM;
    return v;
  }

  function frame(model, view) {
    var v = normalizeView(view);
    var plot_w = v.width - v.margin_left - v.margin_right;
    var plot_h = v.height - v.margin_top - v.margin_bottom;
    var sx = model.total_length > 0 ? plot_w / (model.total_length * 1.1) : 1;
    var sy = model.max_diameter > 0 ? plot_h / (model.max_diameter * 1.2) : 1;
    var scale = Math.min(sx, sy);
    var px_per_mm = scale * v.scale_factor;
    var total_px = model.total_length * px_per_mm;
    return {
      view: v, scale: scale, px_per_mm: px_per_mm,
      plot_w: plot_w, plot_h: plot_h, total_px: total_px,
      origin_x: v.width / 2 - total_px / 2 + v.offset_x,
      origin_y: v.height / 2 + v.offset_y
    };
  }

  /* 桌面版滚轮缩放：以鼠标位置为锚点调整 offset（逐式搬运） */
  function zoomAt(view, mouse_x, mouse_y, dir) {
    var v = normalizeView(view);
    var sf_new = scaleStep(v.scale_factor, dir);
    if (sf_new === v.scale_factor) return { scale_factor: sf_new, offset_x: v.offset_x, offset_y: v.offset_y };
    var lx_before = (mouse_x - v.offset_x) / v.scale_factor;
    var ly_before = (mouse_y - v.offset_y) / v.scale_factor;
    var lx_after = (mouse_x - v.offset_x) / sf_new;
    var ly_after = (mouse_y - v.offset_y) / sf_new;
    return {
      scale_factor: sf_new,
      offset_x: v.offset_x + (lx_after - lx_before) * sf_new,
      offset_y: v.offset_y + (ly_after - ly_before) * sf_new
    };
  }

  /* 取"看起来最舒服"的缩放：不超过 1.0（否则轴会超出按宽度算出的绘图区），
     同时保证尺寸线**及其上方的长度标注**都在画面内。
     桌面版没有这个动作（它固定 0.5，且 setScale() 是无效调用）。 */
  function fitScaleFactor(model, view) {
    var v = normalizeView(view);
    var plot_h = v.height - v.margin_top - v.margin_bottom;
    // 尺寸线 y = origin_y - plot_h*sf - 15，其上 10px 处是长度标注文字
    var by_top = (v.height / 2 - TOP_ROOM) / (plot_h > 0 ? plot_h : 1);
    return Math.max(SCALE_MIN, Math.min(by_top, 1.0));
  }

  /* 默认视口下标注是否都留在画面内（供 UI/测试判定"默认缩放好不好看"） */
  function annotationsVisible(model, view) {
    var fr = frame(model, view);
    return fr.origin_y - fr.plot_h * fr.view.scale_factor - TOP_ROOM >= 0;
  }

  /* ------------------------------------------------------------- 几何生成 */
  function buildGeometry(model, view, theme) {
    var fr = frame(model, view);
    var P = palette(theme);
    var v = fr.view;
    var shapes = [];
    var px = function (x) { return fr.origin_x + x * fr.px_per_mm; };
    var axisX = fr.origin_x + fr.plot_w * v.scale_factor;
    var axisTopY = fr.origin_y - fr.plot_h * v.scale_factor;
    var arrow = 5, half = 2;   // 桌面版 arrow_size=5, arrow_size//2=2

    if (!model.segments.length) return { shapes: [], frame: fr, meta: emptyMeta() };

    /* 1) 坐标轴（X 向右 + 箭头；Y 向上 + 箭头） */
    shapes.push(line(fr.origin_x, fr.origin_y, axisX, fr.origin_y, P.axis, 1));
    shapes.push(line(axisX, fr.origin_y, axisX - arrow, fr.origin_y - half, P.axis, 1));
    shapes.push(line(axisX, fr.origin_y, axisX - arrow, fr.origin_y + half, P.axis, 1));
    shapes.push(line(fr.origin_x, fr.origin_y, fr.origin_x, axisTopY, P.axis, 1));
    shapes.push(line(fr.origin_x, axisTopY, fr.origin_x - half, axisTopY + arrow, P.axis, 1));
    shapes.push(line(fr.origin_x, axisTopY, fr.origin_x + half, axisTopY + arrow, P.axis, 1));

    /* 2) 轴段（灰色矩形，以 X 轴为中线）+ 段号 */
    var ends = [fr.origin_x];
    model.segments.forEach(function (seg, i) {
      var w = seg.length * fr.px_per_mm, h = seg.diameter * fr.px_per_mm;
      var x = ends[ends.length - 1], y = fr.origin_y - h / 2;
      shapes.push(rect(x, y, w, h, P.shaft, P.stroke, 1, "shaft-seg", i + 1));
      shapes.push(text(x + w / 2, y - 5, String(i + 1), 11, P.text, "middle"));
      ends.push(x + w);
    });

    /* 3) 每个轴段上方的尺寸线（两端箭头 + 长度标注） */
    var dimY = fr.origin_y - fr.plot_h * v.scale_factor - 15;
    for (var i = 0; i < ends.length - 1; i++) {
      var s0 = ends[i], s1 = ends[i + 1];
      shapes.push(line(s0, dimY, s1, dimY, P.stroke, 1, "dim"));
      shapes.push(line(s0, dimY, s0 - arrow, dimY - half, P.stroke, 1, "dim"));
      shapes.push(line(s0, dimY, s0 - arrow, dimY + half, P.stroke, 1, "dim"));
      shapes.push(line(s1, dimY, s1 + arrow, dimY - half, P.stroke, 1, "dim"));
      shapes.push(line(s1, dimY, s1 + arrow, dimY + half, P.stroke, 1, "dim"));
      shapes.push(text((s0 + s1) / 2, dimY - 10, fmt2(model.segments[i].length), 11, P.text, "middle"));
    }

    /* 4) 轴承（半透明方块 + 轴下方位置标注） */
    var labelY = fr.origin_y + Math.floor(v.margin_bottom / 2);
    model.bearings.forEach(function (b) {
      var cx = px(b.x), h = b.height * fr.px_per_mm, w = b.T * fr.px_per_mm;
      shapes.push(rect(cx - w / 2, fr.origin_y - h / 2, w, h, P.bearing, P.bearingLine, 1, "bearing", b.side));
      shapes.push(text(cx, labelY, fmt2(b.x), 11, P.text, "middle"));
    });

    /* 5) 齿轮（半透明方块，**以合力点为中心** + 轴下方位置标注）。
          P4c：逐只画。第 1 只沿用历史 tag "gear"（冻结金标逐字段比对，
          单齿轮工况必须一个字节都不变），其余用 "gear2"/"gear3"… */
    model.gears.forEach(function (g, i) {
      var gx = px(g.x);
      var gw = g.width * fr.px_per_mm, gh = g.diameter * fr.px_per_mm;
      shapes.push(rect(gx - gw / 2, fr.origin_y - gh / 2, gw, gh, P.gear, P.gearLine, 1,
                       "gear", i === 0 ? "gear" : "gear" + (i + 1)));
      shapes.push(text(gx, labelY, fmt2(g.x), 11, P.text, "middle"));
    });

    /* 5b) 键带（P4c：每一条传递扭矩的键/花键各自的区间 + 出入标注） */
    model.keys.forEach(function (k) {
      var kx = px(k.start), kw = (k.end - k.start) * fr.px_per_mm;
      var kh = KEY_DRAW_HEIGHT * fr.px_per_mm;
      shapes.push(rect(kx, fr.origin_y - kh / 2, kw, kh, P.key, P.keyLine, 1, "key", k.name));
      shapes.push(text(kx + kw / 2, fr.origin_y - kh / 2 - 5,
                       k.name + (k.role === "in" ? "(入)" : (k.role === "out" ? "(出)" : "")),
                       11, P.keyLine, "middle"));
      shapes.push(text(kx + kw / 2, labelY, fmt2(k.x), 11, P.keyLine, "middle"));
    });

    /* 6) 轴段交界处的坐标（虚线刻度 + 坐标值） */
    for (var j = 1; j < model.cumulative.length; j++) {
      var cxp = px(model.cumulative[j]);
      shapes.push(line(cxp, fr.origin_y - 5, cxp, fr.origin_y + 5, P.axis, 1, "dash"));
      shapes.push(text(cxp, fr.origin_y + 15, fmt2(model.cumulative[j]), 11, P.text, "middle"));
    }

    /* 7) 载荷作用点（径向力蓝色 / 弯矩紫色 / 轴向力橙色）— 全部复刻桌面版 */
    var L = model.loads;
    if (L.draw_radial) {
      var rxp = px(L.radial_pos);
      var sy0 = fr.origin_y - fr.plot_h * v.scale_factor * 0.3, sy1 = sy0 + 30;
      shapes.push(line(rxp, sy0, rxp, sy1, P.radial, 2, "load"));
      shapes.push(line(rxp, sy1, rxp - 7, sy1 - 15, P.radial, 2, "load"));
      shapes.push(line(rxp, sy1, rxp + 7, sy1 - 15, P.radial, 2, "load"));
      shapes.push(text(rxp, sy0 - 10, "径向力", 11, P.radial, "middle"));
      shapes.push(text(rxp, labelY, fmt2(L.radial_pos), 11, P.radial, "middle"));
      shapes.push(line(rxp, fr.origin_y, rxp, labelY, P.radial, 1, "dash"));
    }
    if (L.draw_moment) {
      var mxp = px(L.moment_pos);
      var cy = fr.origin_y - fr.plot_h * v.scale_factor * 0.2, rr = 8, al = 20;
      shapes.push(circle(mxp, cy, rr, "none", P.moment, 2));
      shapes.push(line(mxp - al, cy, mxp - rr, cy, P.moment, 2, "load"));
      shapes.push(line(mxp - al, cy, mxp - al + 6, cy - 6, P.moment, 2, "load"));
      shapes.push(line(mxp - al, cy, mxp - al + 6, cy + 6, P.moment, 2, "load"));
      shapes.push(line(mxp + rr, cy, mxp + al, cy, P.moment, 2, "load"));
      shapes.push(line(mxp + al, cy, mxp + al - 6, cy - 6, P.moment, 2, "load"));
      shapes.push(line(mxp + al, cy, mxp + al - 6, cy + 6, P.moment, 2, "load"));
      shapes.push(text(mxp, cy - rr - 10, "弯矩", 11, P.moment, "middle"));
      shapes.push(text(mxp, labelY, fmt2(L.moment_pos), 11, P.moment, "middle"));
      shapes.push(line(mxp, fr.origin_y, mxp, labelY, P.moment, 1, "dash"));
    }
    if (L.draw_axial) {
      var acy = fr.origin_y - fr.plot_h * v.scale_factor * 0.4, alen = 40;
      var up = L.axial > 0;
      var ax0 = fr.origin_x, ax1 = up ? fr.origin_x + alen : fr.origin_x - alen;
      var axoff = up ? -7 : 7;
      var labelOff = up ? alen + 10 : -alen - 10;
      shapes.push(line(ax0, acy, ax1, acy, P.axial, 2, "load"));
      shapes.push(line(ax1, acy, ax1 + axoff, acy - 7, P.axial, 2, "load"));
      shapes.push(line(ax1, acy, ax1 + axoff, acy + 7, P.axial, 2, "load"));
      shapes.push(text(fr.origin_x + labelOff, acy - 15, "轴向力", 11, P.axial, "middle"));
      shapes.push(text(fr.origin_x, labelY, fmt2(L.axial) + " N", 11, P.axial, "middle"));
      shapes.push(line(fr.origin_x, fr.origin_y, fr.origin_x, labelY, P.axial, 1, "dash"));
    }

    /* 8) X 轴标签 */
    shapes.push(text(fr.origin_x + (fr.plot_w * v.scale_factor) / 2, v.height - 5, "轴向位置 (mm)", 13, P.text, "middle"));

    return {
      shapes: shapes,
      frame: fr,
      meta: {
        total_length: model.total_length,
        max_diameter: model.max_diameter,
        scale: fr.scale,
        scale_factor: v.scale_factor,
        px_per_mm: fr.px_per_mm,
        origin_x: fr.origin_x,
        origin_y: fr.origin_y,
        total_px: fr.total_px,
        dim_y: dimY,
        label_y: labelY,
        view: { width: v.width, height: v.height },
        counts: {
          segments: model.segments.length,
          bearings: model.bearings.length,
          gear: model.gears.length,
          keys: model.keys.length,
          loads: (L.draw_radial ? 1 : 0) + (L.draw_moment ? 1 : 0) + (L.draw_axial ? 1 : 0),
          shapes: shapes.length
        }
      }
    };
  }

  function emptyMeta() {
    return { total_length: 0, max_diameter: 0, scale: 0, scale_factor: 0, px_per_mm: 0,
             origin_x: 0, origin_y: 0, total_px: 0, dim_y: 0, label_y: 0,
             view: { width: 0, height: 0 },
             counts: { segments: 0, bearings: 0, gear: 0, loads: 0, shapes: 0 } };
  }

  /* ------------------------------------------------------------- shape 工具 */
  function line(x1, y1, x2, y2, stroke, w, role) {
    return { kind: "line", x1: x1, y1: y1, x2: x2, y2: y2, stroke: stroke, width: w || 1, role: role || "" };
  }
  function rect(x, y, w, h, fill, stroke, sw, role, tag) {
    return { kind: "rect", x: x, y: y, w: w, h: h, fill: fill, stroke: stroke, width: sw, role: role || "", tag: tag === undefined ? "" : tag };
  }
  function circle(cx, cy, r, fill, stroke, sw) {
    return { kind: "circle", cx: cx, cy: cy, r: r, fill: fill, stroke: stroke, width: sw || 1 };
  }
  function text(x, y, s, size, fill, anchor) {
    return { kind: "text", x: x, y: y, text: s, size: size || 11, fill: fill, anchor: anchor || "start" };
  }

  /* ------------------------------------------------------------- SVG 序列化 */
  function r2(v) { return Math.round(v * 1000) / 1000; }

  /* 注意：配色在 buildGeometry(model, view, theme) 里就已定稿（写进 shape 的 stroke/fill），
     本函数只负责序列化 —— 所以换主题必须重建几何，不能只把 theme 传给 toSVG。 */
  function toSVG(geom) {
    var fr = geom.frame, v = fr.view;
    var out = [];
    out.push('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ' + r2(v.width) + " " + r2(v.height) +
             '" preserveAspectRatio="xMidYMid meet" class="shaftsvg" role="img" aria-label="轴结构示意图">');
    out.push('<rect x="0" y="0" width="' + r2(v.width) + '" height="' + r2(v.height) + '" fill="none"/>');
    geom.shapes.forEach(function (s) {
      if (s.kind === "line") {
        out.push('<line x1="' + r2(s.x1) + '" y1="' + r2(s.y1) + '" x2="' + r2(s.x2) + '" y2="' + r2(s.y2) +
                 '" stroke="' + s.stroke + '" stroke-width="' + s.width + '"' +
                 (s.role === "dash" ? ' stroke-dasharray="3 3"' : "") + "/>");
      } else if (s.kind === "rect") {
        out.push('<rect x="' + r2(s.x) + '" y="' + r2(s.y) + '" width="' + r2(s.w) + '" height="' + r2(s.h) +
                 '" fill="' + s.fill + '" stroke="' + s.stroke + '" stroke-width="' + s.width + '"/>');
      } else if (s.kind === "circle") {
        out.push('<circle cx="' + r2(s.cx) + '" cy="' + r2(s.cy) + '" r="' + r2(s.r) +
                 '" fill="' + s.fill + '" stroke="' + s.stroke + '" stroke-width="' + s.width + '"/>');
      } else if (s.kind === "text") {
        out.push('<text x="' + r2(s.x) + '" y="' + r2(s.y) + '" font-size="' + s.size +
                 '" text-anchor="' + s.anchor + '" fill="' + s.fill +
                 '" font-family="Inter,Segoe UI,PingFang SC,Microsoft YaHei,sans-serif">' +
                 escapeXML(s.text) + "</text>");
      }
    });
    out.push("</svg>");
    return out.join("");
  }

  function escapeXML(s) {
    return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
                    .replace(/"/g, "&quot;");
  }

  return {
    DEFAULT_VIEW: DEFAULT_VIEW, MARGIN_LEFT: MARGIN_LEFT, MARGIN_RIGHT: MARGIN_RIGHT,
    MARGIN_TOP: MARGIN_TOP, MARGIN_BOTTOM: MARGIN_BOTTOM,
    BEARING_DRAW_HEIGHT: BEARING_DRAW_HEIGHT, GEAR_DRAW_DIAMETER: GEAR_DRAW_DIAMETER,
    SCALE_MIN: SCALE_MIN, SCALE_MAX: SCALE_MAX, ZOOM_STEP: ZOOM_STEP,
    KEY_DRAW_HEIGHT: KEY_DRAW_HEIGHT,
    buildModel: buildModel, frame: frame, buildGeometry: buildGeometry, toSVG: toSVG,
    zoomAt: zoomAt, fitScaleFactor: fitScaleFactor, annotationsVisible: annotationsVisible,
    normalizeView: normalizeView, palette: palette
  };
});
