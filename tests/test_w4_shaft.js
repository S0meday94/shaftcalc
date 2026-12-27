/* tests/test_w4_shaft.js —— W4 轴图几何测试（Node，无依赖）
 *
 * 三层检查：
 *  ① 不变量：从 API 标量**独立重算**期望像素位置，与几何模块输出比对
 *     （不是"用同一个公式算两遍"：期望值用 payload 里的 results 标量 + 视口参数
 *       在测试里重新推导，因此能抓出映射写错、坐标反了、比例失真）；
 *  ② 交叉核对：段宽之比 == 段长之比、相邻段严丝合缝、轴承/齿轮中心与
 *     results.o_DE_bearing_mid / o_gear_force 对齐；
 *  ③ 冻结金标：整套几何（四舍五入到 1e-6）与 tests/w4_shaft_geometry_golden.json
 *     逐字段比对 —— 任何布局漂移都会被报出来，而不是"看着差不多"。
 *
 * 用法：
 *   node tests/test_w4_shaft.js              # 校验
 *   node tests/test_w4_shaft.js --update     # 重新生成金标（需人工确认 diff）
 *
 * 前置：tests/snap/_payload_<SCEN>.json 由 dump_payloads_all.py 生成（run_all.sh 会跑）。
 */
"use strict";
const fs = require("fs");
const path = require("path");
const S = require(path.join(__dirname, "..", "frontend", "shaft.js"));

const SNAP = path.join(__dirname, "snap");
const GOLDEN_PATH = path.join(__dirname, "w4_shaft_geometry_golden.json");
// 工况名单来自 Python 侧落盘的索引（tests/dump_payloads_all.py），避免两边各写一份而漂移
function loadScenarios() {
  const p = path.join(SNAP, "_payload_index.json");
  if (!fs.existsSync(p)) {
    throw new Error("缺 " + p + "（先跑 tests/dump_payloads_all.py）");
  }
  return JSON.parse(fs.readFileSync(p, "utf8")).scenarios;
}
const SCENARIOS = loadScenarios();
// 冻结金标所用视口 = 出厂默认视口（含默认缩放 0.5，与桌面版实际值一致）
const VIEW = Object.assign({}, S.DEFAULT_VIEW);

let checks = 0, fails = 0;
function ok(cond, msg, extra) {
  checks++;
  if (!cond) { fails++; console.log("  ❌ " + msg + (extra === undefined ? "" : "  → " + extra)); }
}
function near(a, b, tol, msg) {
  const d = Math.abs(a - b);
  ok(d <= tol, msg, `${a} vs ${b} (Δ=${d.toExponential(2)})`);
}
function loadPayload(scen) {
  const p = path.join(SNAP, "_payload_" + scen + ".json");
  if (!fs.existsSync(p)) throw new Error("缺 payload：" + p + "（先跑 tests/dump_payloads_all.py）");
  return JSON.parse(fs.readFileSync(p, "utf8"));
}
const pick = (shapes, role) => shapes.filter(s => s.role === role);
const texts = shapes => shapes.filter(s => s.kind === "text").map(s => s.text);
const r6 = v => Math.round(v * 1e6) / 1e6;

/* ------------------------------------------------------------ ① 每工况不变量 */
function checkScenario(scen, payload) {
  const r = payload.results;
  const model = S.buildModel(payload);
  const geom = S.buildGeometry(model, VIEW, "dark");
  const fr = geom.frame;
  const meta = geom.meta;
  const sh = geom.shapes;
  const pxmm = fr.px_per_mm;

  // 轴段/总长/最大直径：与 payload 原值一致（不做任何换算）
  const segLens = r.shaft_segments.map(s => s.length);
  const L = segLens.reduce((a, b) => a + b, 0);
  near(model.total_length, L, 1e-9 * L, `${scen} 总长取自 shaft_segments`);
  near(model.max_diameter, Math.max(...r.shaft_segments.map(s => s.diameter)), 1e-12,
       `${scen} 最大直径取自 shaft_segments`);

  // 框架公式：在测试里按文档独立重算一遍
  const plotW = VIEW.width - S.MARGIN_LEFT - S.MARGIN_RIGHT;
  const plotH = VIEW.height - S.MARGIN_TOP - S.MARGIN_BOTTOM;
  const scale = Math.min(plotW / (L * 1.1), plotH / (model.max_diameter * 1.2));
  near(fr.scale, scale, 1e-12, `${scen} scale = min(宽/1.1L, 高/1.2D)`);
  near(pxmm, scale * VIEW.scale_factor, 1e-12, `${scen} px_per_mm = scale × scale_factor`);
  near(meta.total_px, L * pxmm, 1e-9 * L * pxmm, `${scen} total_px = L × px_per_mm`);
  near(fr.origin_x, VIEW.width / 2 - meta.total_px / 2, 1e-9, `${scen} origin_x 居中`);
  near(fr.origin_y, VIEW.height / 2, 1e-12, `${scen} origin_y = height/2`);
  near(meta.dim_y, fr.origin_y - plotH * VIEW.scale_factor - 15, 1e-12, `${scen} 尺寸线 y`);

  // 轴段矩形：宽度 ∝ 长度、以 X 轴为中线、首尾相接、总宽 == total_px
  const segs = pick(sh, "shaft-seg");
  ok(segs.length === r.shaft_segments.length, `${scen} 轴段矩形个数 == 段数`,
     `${segs.length} vs ${r.shaft_segments.length}`);
  let acc = 0;
  for (let i = 0; i < segs.length; i++) {
    const rect = segs[i];
    near(rect.w, r.shaft_segments[i].length * pxmm, 1e-9 * pxmm * r.shaft_segments[i].length,
         `${scen} 段${i + 1} 宽 = 长度 × px_per_mm`);
    near(rect.h, r.shaft_segments[i].diameter * pxmm, 1e-9 * pxmm * r.shaft_segments[i].diameter,
         `${scen} 段${i + 1} 高 = 直径 × px_per_mm`);
    near(rect.y + rect.h / 2, fr.origin_y, 1e-9, `${scen} 段${i + 1} 垂直居中于 X 轴`);
    near(rect.x, fr.origin_x + acc * pxmm, 1e-7, `${scen} 段${i + 1} 起点 = origin_x + 累计长度`);
    acc += r.shaft_segments[i].length;
  }
  near(acc, L, 1e-9 * L, `${scen} 累计长度 == 总长`);
  const last = segs[segs.length - 1];
  near(last.x + last.w, fr.origin_x + meta.total_px, 1e-7, `${scen} 末段右端 = origin_x + total_px`);
  // 段宽之比 == 段长之比（比例保真，且不受 scale 影响）
  if (segs.length >= 2) {
    near(segs[0].w / segs[1].w, r.shaft_segments[0].length / r.shaft_segments[1].length,
         1e-12, `${scen} 段宽之比 == 段长之比`);
  }

  // 轴承：中心 = results.o_DE_bearing_mid（已金标验证的标量）
  const bs = pick(sh, "bearing");
  ok(bs.length === 2, `${scen} 两个轴承方块`, String(bs.length));
  const expectBearing = [
    { side: "DE", x: r.o_DE_bearing_mid, T: r.DE_bearing_T },
    { side: "NDE", x: r.o_NDE_bearing_mid, T: r.NDE_bearing_T }
  ];
  expectBearing.forEach(eb => {
    const rect = bs.find(b => b.tag === eb.side);
    ok(!!rect, `${scen} ${eb.side} 轴承存在`);
    if (!rect) return;
    near(rect.x + rect.w / 2, fr.origin_x + eb.x * pxmm, 1e-7,
         `${scen} ${eb.side} 轴承中心 = origin_x + o_${eb.side}_bearing_mid × px_per_mm`);
    near(rect.w, eb.T * pxmm, 1e-9, `${scen} ${eb.side} 轴承宽 = T × px_per_mm`);
    near(rect.h, S.BEARING_DRAW_HEIGHT * pxmm, 1e-12,
         `${scen} ${eb.side} 轴承高 = 100mm（桌面版固定绘制尺寸）× px_per_mm`);
  });

  // 齿轮：以合力点为中心、宽 = 齿宽 b、高 = 200mm
  const gs = pick(sh, "gear");
  const gearB = (r.gear_info || {}).width;
  ok(gs.length === 1, `${scen} 一个齿轮方块`, String(gs.length));
  if (gs.length === 1) {
    const g = gs[0];
    // 齿轮方块**以合力点为中心**（2026-10-01 修正；此前按"右边界对齐合力点"画，
    // 整体左移 b/2，与扭矩图齿轮带是同一处口径错误）
    near(g.x + g.w / 2, fr.origin_x + r.o_gear_force * pxmm, 1e-7,
         `${scen} 齿轮中心 = origin_x + o_gear_force × px_per_mm`);
    near(g.x + g.w, fr.origin_x + (r.o_gear_force + gearB / 2) * pxmm, 1e-7,
         `${scen} 齿轮右端面 = 合力点 + b/2（即用户输入的装配位置）`);
    near(g.x, fr.origin_x + (r.o_gear_force - gearB / 2) * pxmm, 1e-7,
         `${scen} 齿轮左端面 = 合力点 − b/2`);
    near(g.w, gearB * pxmm, 1e-9, `${scen} 齿轮宽 = gear_info.width(=齿宽 b) × px_per_mm`);
    near(g.h, S.GEAR_DRAW_DIAMETER * pxmm, 1e-12,
         `${scen} 齿轮高 = 200mm（桌面版固定绘制尺寸）× px_per_mm`);
  }

  // 标注文本：段长 / 段号 / 交界坐标 / 轴承与齿轮位置
  const T = texts(sh);
  r.shaft_segments.forEach((s, i) => {
    ok(T.includes(s.length.toFixed(2)), `${scen} 段${i + 1} 长度标注 "${s.length.toFixed(2)}"`);
    ok(T.includes(String(i + 1)), `${scen} 段号 "${i + 1}"`);
  });
  let cum = 0;
  r.shaft_segments.forEach(s => { cum += s.length; ok(T.includes(cum.toFixed(2)), `${scen} 交界坐标 "${cum.toFixed(2)}"`); });
  ok(T.includes(Number(r.o_DE_bearing_mid).toFixed(2)), `${scen} DE 轴承位置标注`);
  ok(T.includes(Number(r.o_NDE_bearing_mid).toFixed(2)), `${scen} NDE 轴承位置标注`);
  ok(T.includes(Number(r.o_gear_force).toFixed(2)), `${scen} 齿轮合力点标注`);
  ok(T.includes("轴向位置 (mm)"), `${scen} X 轴标签`);

  // 载荷标记：每个标记都是"有值才画"
  const wantRadial = (Number(r.o_Ext_force_radial) || 0) > 0;
  const wantMoment = (Number(r.o_Ext_bending) || 0) > 0;
  const wantAxial = (Number(r.Ext_force_axial) || 0) !== 0;
  ok(meta.counts.loads === (wantRadial ? 1 : 0) + (wantMoment ? 1 : 0) + (wantAxial ? 1 : 0),
     `${scen} 载荷标记数 == 有值项个数`, String(meta.counts.loads));
  ok(T.includes("径向力") === wantRadial, `${scen} 径向力标记只在位置 > 0 时出现`);
  ok(T.includes("弯矩") === wantMoment, `${scen} 弯矩标记只在位置 > 0 时出现`);
  ok(T.includes("轴向力") === wantAxial, `${scen} 轴向力标记只在力值 ≠ 0 时出现`);
  if (wantRadial) {
    near(Number(T.find(t => t === Number(r.o_Ext_force_radial).toFixed(2))),
         Number(r.o_Ext_force_radial).toFixed(2), 1e-9, `${scen} 径向力位置标注`);
  }
  if (wantAxial) {
    const v = Number(r.Ext_force_axial);
    ok(T.includes(v.toFixed(2) + " N"), `${scen} 轴向力值标注 "${v.toFixed(2)} N"`);
    // 方向：正 → 指向 X 正方向；负 → 指向负方向
    const horiz = pick(sh, "load").filter(l => Math.abs(l.y1 - l.y2) < 1e-9);
    const arrow = horiz.find(l => Math.abs(l.x1 - fr.origin_x) < 1e-9);
    ok(!!arrow, `${scen} 轴向力箭头起于坐标原点`);
    if (arrow) ok(Math.sign(arrow.x2 - arrow.x1) === Math.sign(v),
                  `${scen} 轴向力箭头方向 == 力值符号`, `${arrow.x2 - arrow.x1} vs ${v}`);
  }

  return geom;
}

/* ------------------------------------------------------------ ② 交互（缩放） */
function checkZoom() {
  const model = S.buildModel(loadPayload(SCENARIOS[0]));
  const base = S.normalizeView(VIEW);
  [400, 640, 900].forEach(mx => {
    const out = S.zoomAt(base, mx, 200, 1);
    // 锚点性质：鼠标处的逻辑坐标在缩放前后不变（桌面版滚轮公式的直接推论）
    const before = (mx - base.offset_x) / base.scale_factor;
    const after = (mx - out.offset_x) / out.scale_factor;
    near(after, before, 1e-6, `滚轮放大锚点不变 (x=${mx})`);
  });
  near(S.zoomAt(base, 500, 200, 1).scale_factor, base.scale_factor * S.ZOOM_STEP, 1e-12, "放大步长 ×1.1");
  near(S.zoomAt(base, 500, 200, -1).scale_factor, base.scale_factor / S.ZOOM_STEP, 1e-12, "缩小步长 ÷1.1");
  let up = base, down = base;
  for (let i = 0; i < 60; i++) { up = S.zoomAt(up, 500, 200, 1); down = S.zoomAt(down, 500, 200, -1); }
  near(up.scale_factor, S.SCALE_MAX, 1e-9, `放大上限 ${S.SCALE_MAX}`);
  near(down.scale_factor, S.SCALE_MIN, 1e-9, `缩小下限 ${S.SCALE_MIN}`);
  const fit = S.fitScaleFactor(model, base);
  ok(fit > 0 && fit <= 1, "适应缩放落在 (0,1]", String(fit));
  ok(S.annotationsVisible(model, Object.assign({}, base, { scale_factor: fit })),
     "适应缩放后尺寸线及其长度标注仍在画面内");
  ok(S.annotationsVisible(model, S.DEFAULT_VIEW), "默认缩放下标注都在画面内（不会顶出画布）");
  near(S.normalizeView({}).scale_factor, S.DEFAULT_VIEW.scale_factor, 1e-12, "归一化补上默认缩放");
  // 默认缩放 == 桌面版实际生效的 0.5（setScale(0.7) 是无效调用）
  near(S.DEFAULT_VIEW.scale_factor, 0.5, 1e-12, "默认缩放与桌面版实际值一致 0.5");
}

/* ------------------------------------------------------------ ③ 退化输入 */
function checkDegenerate() {
  [{}, { results: {} }, { results: { shaft_segments: [] } },
   { results: { shaft_segments: [{ length: 0, diameter: 0 }] } }].forEach((bad, i) => {
    const g = S.buildGeometry(S.buildModel(bad), VIEW, "dark");
    ok(g.shapes.length === 0, `退化输入 #${i} 不产生图形也不抛异常`, String(g.shapes.length));
  });
  const noGear = { results: { shaft_segments: [{ length: 100, diameter: 40 }] } };
  const g2 = S.buildGeometry(S.buildModel(noGear), VIEW, "dark");
  ok(pick(g2.shapes, "gear").length === 0, "缺齿轮信息时不画齿轮");
  ok(pick(g2.shapes, "shaft-seg").length === 1, "缺齿轮信息时仍画轴段");
  // SVG 可序列化且自洽
  const svg = S.toSVG(g2);
  ok(svg.startsWith("<svg") && svg.endsWith("</svg>"), "SVG 首尾标签");
  ok(!/NaN|undefined|Infinity/.test(svg), "SVG 里不含 NaN/undefined/Infinity");
  const open = (svg.match(/<text/g) || []).length, close = (svg.match(/<\/text>/g) || []).length;
  ok(open === close, "text 标签成对", `${open}/${close}`);
  // 配色在 buildGeometry 里定稿：浅色主题必须与桌面版同色（黑笔画）
  const gLight = S.buildGeometry(S.buildModel(noGear), VIEW, "light");
  const svgLight = S.toSVG(gLight);
  ok(svgLight.indexOf('stroke="#000000"') > 0, "浅色主题用桌面版黑色笔画");
  ok(svgLight.indexOf("rgb(180,180,180)") > 0, "浅色主题轴体填充与桌面版一致 rgb(180,180,180)");
  ok(svg.indexOf('stroke="#000000"') < 0, "深色主题不用黑笔画（否则深底看不见）");
}

/* ------------------------------------------------------------------- 主流程 */
const goldens = {};
let payloadCount = 0;
SCENARIOS.forEach(scen => {
  const payload = loadPayload(scen);
  payloadCount++;
  const geom = checkScenario(scen, payload);
  goldens[scen] = {
    meta: Object.fromEntries(Object.keys(geom.meta).sort().map(k => [k, geom.meta[k]])),
    shapes: geom.shapes.map(s => {
      const o = {};
      Object.keys(s).sort().forEach(k => { o[k] = (typeof s[k] === "number") ? r6(s[k]) : s[k]; });
      return o;
    })
  };
});
checkZoom();
checkDegenerate();

/* 冻结金标比对 */
if (process.argv.includes("--update")) {
  fs.writeFileSync(GOLDEN_PATH, JSON.stringify(goldens, null, 1), "utf8");
  console.log(`[golden] 已重写 ${path.relative(process.cwd(), GOLDEN_PATH)}`);
} else {
  const golden = JSON.parse(fs.readFileSync(GOLDEN_PATH, "utf8"));
  SCENARIOS.forEach(scen => {
    const a = JSON.stringify(goldens[scen]), b = JSON.stringify(golden[scen]);
    if (a !== b) {
      fails++; checks++;
      console.log(`  ❌ ${scen} 几何与冻结金标不一致`);
      const ga = goldens[scen], gb = golden[scen];
      if (JSON.stringify(ga.meta) !== JSON.stringify(gb.meta)) {
        Object.keys(gb.meta).forEach(k => {
          if (JSON.stringify(ga.meta[k]) !== JSON.stringify(gb.meta[k])) {
            console.log(`        meta.${k}: 现在=${JSON.stringify(ga.meta[k])} 金标=${JSON.stringify(gb.meta[k])}`);
          }
        });
      }
      for (let i = 0; i < Math.max(ga.shapes.length, gb.shapes.length); i++) {
        if (JSON.stringify(ga.shapes[i]) !== JSON.stringify(gb.shapes[i])) {
          console.log(`        shape[${i}] 现在=${JSON.stringify(ga.shapes[i])}`);
          console.log(`                 金标=${JSON.stringify(gb.shapes[i])}`);
          break;
        }
      }
    } else { checks++; }
  });
}

console.log(`[W4 轴图] 工况 ${payloadCount} 个 · 检查 ${checks} 条 · 失败 ${fails} 条`);
process.exit(fails ? 1 : 0);
