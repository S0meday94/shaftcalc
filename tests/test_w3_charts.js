/* tests/test_w3_charts.js
 * 验收「图表数值与 API 返回一致」（W3）。
 * 拿一份**真实** API 响应，跑前端的图表构造函数，逐点核对
 * ECharts series.data 与 API 数组是否**完全相同**（=== ，不是近似）。
 * 运行: node tests/test_w3_charts.js
 */
const fs = require("fs");
const path = require("path");
const charts = require(path.join(__dirname, "..", "frontend", "charts.js"));

const payloadPath = path.join(__dirname, "snap", "_w3_payload.json");
const payload = JSON.parse(fs.readFileSync(payloadPath, "utf8"));

let fails = [];
let checked = 0;

function ok(name, cond, detail) {
  console.log(`  ${cond ? "✅" : "❌"} ${name}${cond ? "" : "  " + (detail || "")}`);
  if (!cond) fails.push(name);
}

// 期望的 series 名字 → API 数组键（独立于 charts.js 写死，避免"自己验自己"）
const EXPECT = {
  bending: {
    "Mxy (齿轮径向力)": "y_Mxy_Fr_dense",
    "Mxz": "y_Mxz_Fr_dense",
    "合成 M": "y_M_Fr_dense",
    "外部径向力": "y_Mxy_ext_radial_dense",
    "外部弯矩": "y_Mxy_B_ext_dense"
  },
  deflection: { "XY 平面": "xy_um", "XZ 平面": "xz_um", "合成": "total_um" }
};

function checkSeries(kind, opt, src) {
  ok(`${kind}：图表已生成`, !!opt);
  if (!opt) return;
  const want = EXPECT[kind];
  const present = opt.series.map(s => s.name);
  let allLen = true, allVal = true, firstBad = "";
  Object.keys(want).forEach(name => {
    const arr = src[want[name]];
    if (!arr) return;                     // 该曲线本工况无数据（如无外载）
    if (present.indexOf(name) < 0) { ok(`${kind}/${name} 出现在图里`, false, `仅有 ${present}`); return; }
    const s = opt.series[present.indexOf(name)];
    if (s.data.length !== arr.length) { allLen = false; firstBad = `${name} 点数 ${s.data.length}≠${arr.length}`; return; }
    for (let i = 0; i < arr.length; i++) {
      checked++;
      if (s.data[i][0] !== src.x[i] || s.data[i][1] !== arr[i]) {
        allVal = false;
        if (!firstBad) firstBad = `${name}[${i}] 图=${JSON.stringify(s.data[i])} API=[${src.x[i]},${arr[i]}]`;
        break;
      }
    }
  });
  ok(`${kind}：每条曲线点数与 API 一致`, allLen, firstBad);
  ok(`${kind}：每个数值与 API **完全相同**（=== ）`, allVal, firstBad);
}

const opt = charts.buildAll(payload);
ok("三条曲线都构造成功（弯矩/挠度/扭矩）", !!opt.bending && !!opt.deflection && !!opt.torque);

console.log("\n【弯矩图】");
checkSeries("bending", opt.bending, payload.diagrams.bending);
const mk = payload.diagrams.bending.markers || [];
const mkline = (opt.bending.series[0].markLine || {}).data || [];
ok(`特征位置虚线标注 ${mk.length} 条`, mkline.length === mk.length,
   `图=${mkline.length} API=${mk.length}`);
ok("标注位置与 API 完全相同",
   mkline.every((d, i) => d.xAxis === mk[i].x && d.name === mk[i].label));

console.log("\n【挠度曲线】");
checkSeries("deflection", opt.deflection, payload.diagrams.deflection);

console.log("\n【扭矩图】");
const tq = (payload.diagrams || {}).torque;
ok("diagrams.torque 存在（优先用它，而非 101 点均匀采样）", !!(tq && tq.x && tq.x.length));
ok("扭矩图已生成", !!opt.torque);
if (opt.torque && tq) {
  const s0 = opt.torque.series[0];
  const data = s0.data;
  ok(`点数 ${data.length} == API ${tq.x.length}`, data.length === tq.x.length);
  let same = true, bad = "";
  for (let i = 0; i < tq.x.length; i++) {
    checked++;
    if (data[i][0] !== tq.x[i] || data[i][1] !== tq.y[i]) {
      same = false; if (!bad) bad = `[${i}] 图=${JSON.stringify(data[i])} API=[${tq.x[i]},${tq.y[i]}]`; break;
    }
  }
  ok("每个数值与 API **完全相同**（=== ）", same, bad);

  // 形状校验：不能再出现阶梯渲染（原 torque_func 的斜坡是线性的）
  ok("未使用 step 阶梯渲染（W3 曾错用 step:\"middle\"）", s0.step === undefined,
     `step=${s0.step}`);

  // 跳变点必须有两个点（同 x 双值）→ 折线能竖直跳变
  const knots = tq.knots || [];
  const dupKnots = knots.filter(k => tq.x.filter(v => v === k).length >= 2);
  ok(`跳变点 ${knots.length} 个中 ${dupKnots.length} 个有左右极限双点`,
     knots.length > 0 && dupKnots.length === knots.length,
     `knots=${knots} 双点=${dupKnots}`);

  // 斜坡确实被画成斜线（取一段跳变点之间的点，检查存在非水平、非竖直的斜率）
  let hasSlope = false;
  for (let i = 1; i < data.length; i++) {
    const a = data[i - 1], b = data[i];
    if (b[0] > a[0] && b[1] !== a[1]) { hasSlope = true; break; }
  }
  ok("曲线含真实斜坡（非纯阶梯）", hasSlope);
}

console.log(`\n共核对 ${checked} 个数值点。`);
if (fails.length) { console.log(`❌ 失败 ${fails.length} 项: ${fails.join(" / ")}`); process.exit(1); }
console.log("🎉 图表数值与 API 返回完全一致");
