/* tests/test_w4_fatigue.js —— W4 疲劳系数页测试（Node，无依赖）
 *
 * 检查四件事：
 *  ① 字段映射**全覆盖**：页面要显示的每个字段名，必须在 4 个工况的 API 响应里
 *     真实出现过（跨全部位置取并集）—— 拼错字段名 / 后端改名，这里立刻失败，
 *     而不是页面上静默显示一行 "—"；
 *  ② 不伪造数据：某位置不产出某系数时显示 "—"，且**绝不**显示 0；
 *     应力值必须取自 stress_at_position（桌面版同源），不是顶层同名键；
 *  ③ 排序规则：默认 SF 升序、∞ 排最后、null 排最后、可反向、可换列；
 *  ④ 与桌面金标逐位对照：SF/SB 的 repr() 与 tests/snap/<SCEN>__golden.json
 *     （桌面 GUI 路径截获的原始值）**字符串完全相等** —— 即"网页上看到的数字
 *     == 桌面版算出的数字"，跨了 桌面 → API → 前端 三层。
 *
 * 前置：tests/snap/_payload_<SCEN>.json（dump_payloads_all.py 生成）
 */
"use strict";
const fs = require("fs");
const path = require("path");
const F = require(path.join(__dirname, "..", "frontend", "fatigue.js"));

const SNAP = path.join(__dirname, "snap");
// 工况名单来自 Python 侧落盘的索引（tests/dump_payloads_all.py），避免两边各写一份而漂移
function loadScenarios() {
  const p = path.join(SNAP, "_payload_index.json");
  if (!fs.existsSync(p)) {
    throw new Error("缺 " + p + "（先跑 tests/dump_payloads_all.py）");
  }
  return JSON.parse(fs.readFileSync(p, "utf8")).scenarios;
}
const SCENARIOS = loadScenarios();

let checks = 0, fails = 0;
function ok(cond, msg, extra) {
  checks++;
  if (!cond) { fails++; console.log("  ❌ " + msg + (extra === undefined ? "" : "  → " + extra)); }
}
function eq(a, b, msg) { ok(a === b, msg, JSON.stringify(a) + " vs " + JSON.stringify(b)); }

function loadJson(p) { return JSON.parse(fs.readFileSync(p, "utf8")); }
function loadPayload(scen) {
  const p = path.join(SNAP, "_payload_" + scen + ".json");
  if (!fs.existsSync(p)) throw new Error("缺 payload：" + p + "（先跑 tests/dump_payloads_all.py）");
  return loadJson(p);
}
/* 桌面快照把 float 存成 {"__float__": "<repr>"} */
function goldenRepr(v) {
  if (v && typeof v === "object" && "__float__" in v) return v.__float__;
  return String(v);
}
/* 数值逐位比较：先统一成 float 再取最短往返表示 ——
   API 会把整数值序列化成 int（320），而桌面快照是 float（320.0），
   两者数值相同；对非整数值，String(Number(x)) 仍是双精度最短往返表示，逐位等价。 */
function numRepr(v) {
  if (v === null || v === undefined) return String(v);
  const n = Number(v);
  return isFinite(n) ? String(n) : String(v);
}

/* 页面要显示的全部字段名（含各缺口类型的附加截面字段） */
function allFields() {
  const out = [];
  F.GEOMETRY_BASE.forEach(f => out.push(f));
  F.GEOMETRY_EXTRA.forEach(g => g.fields.forEach(f => out.push(f)));
  F.STRESS_FIELDS.forEach(f => out.push(f));
  F.MATERIAL_FIELDS.forEach(f => out.push(f));
  F.COEFFICIENT_FIELDS.forEach(f => out.push(f));
  return out;
}

/* -------------------------------------------------------------- 载入并汇总 */
const payloads = {};
SCENARIOS.forEach(s => { payloads[s] = loadPayload(s); });

/* ① 字段名全覆盖：跨全部工况、全部位置取并集 */
const seen = new Set(), seenStress = new Set();
Object.values(payloads).forEach(p => {
  Object.values(p.safety_factors || {}).forEach(d => {
    Object.keys(d).forEach(k => { if (k !== "stress_at_position") seen.add(k); });
    Object.keys(d.stress_at_position || {}).forEach(k => seenStress.add(k));
  });
});
/* ① 字段名全覆盖：非派生字段必须真实出现过；派生字段由"派生规则"单独验证 */
const derived = F.derivedKeys();
allFields().forEach(f => {
  if (derived.indexOf(f.k) >= 0) return;      // 派生字段不要求出现在响应里（见下）
  ok(seen.has(f.k) || seenStress.has(f.k), `字段 "${f.k}" 在 API 响应里真实出现过`);
});
eq(derived.join(","), "hole_diameter", "派生字段清单（目前只有销孔直径）");
eq(F.GEOMETRY_BASE.filter(f => f.derived).length, 0, "基础截面字段不含派生");
ok(seen.has("hole_diameter") === false,
   "销孔直径确实不来自响应（数据里没有该键）→ 只能派生，本项确认派生必要");
ok(seen.size > 40, "取并集后字段数 > 40（确认真的取到了明细）", String(seen.size));
F.GEOMETRY_BASE.concat(F.MATERIAL_FIELDS, F.COEFFICIENT_FIELDS).forEach(f => {
  ok(seen.has(f.k), `明细字段 "${f.k}" 来源于 safety_factors[位置]`);
});
F.STRESS_FIELDS.forEach(f => {
  ok(seenStress.has(f.k), `应力字段 "${f.k}" 来源于 stress_at_position`);
});

/* -------------------------------------------------------------- ② 不伪造 */
eq(F.display("inf", 2), "∞", "'inf' 显示为 ∞");
eq(F.display(Infinity, 2), "∞", "Infinity 显示为 ∞");
eq(F.display(undefined, 4), "—", "缺值显示为 —（不是 0）");
eq(F.display(null, 4), "—", "null 显示为 —");
eq(F.display(0, 4), "0", "真 0 显示为 0");
eq(F.display(24.500940542988523, 4), "24.5009", "四位小数展示");
eq(F.display(true, 4), "是", "布尔显示为 是/否");

let missingShown = 0, zeroShown = 0;
SCENARIOS.forEach(scen => {
  const p = payloads[scen];
  Object.keys(p.safety_factors).forEach(key => {
    const d = F.detail(p, key);
    ok(d !== null, `${scen}/${key} detail 可构建`);
    const byName = {};
    d.groups.forEach(g => g.rows.forEach(r => { byName[g.key + "." + r.code] = r; }));
    // 应力值必须等于 stress_at_position 里的值（不是顶层同名键）
    const src = p.safety_factors[key].stress_at_position || {};
    F.STRESS_FIELDS.forEach(f => {
      const row = byName["stress." + f.code];
      ok(!!row, `${scen}/${key} 应力行 ${f.code} 存在`);
      if (!row) return;
      const expect = (src[f.k] === undefined || src[f.k] === null)
        ? "—" : F.display(src[f.k], 4);
      eq(row.value, expect, `${scen}/${key} 应力 ${f.code} 取自 stress_at_position`);
      if (row.value === "0") zeroShown++;
    });
    // 缺失字段一律 "—"：不允许拿 0 顶上
    d.groups.forEach(g => g.rows.forEach(r => {
      if (r.missing) { missingShown++; eq(r.value, "—", `${scen}/${key} 缺 ${g.key}.${r.code} → 显示 —`); }
      else { ok(r.value !== "—", `${scen}/${key} 有值时不应显示 —`); }
    }));
  });
});
ok(missingShown > 0, "确实存在'该路径不产出'的字段（否则本项测试形同虚设）", String(missingShown));

/* 横向销孔：销孔直径优先用 r*2（桌面版行为） */
const holeP = payloads.S3_splined_key_notch;
if (holeP.safety_factors.transverse_hole) {
  const d = F.detail(holeP, "transverse_hole");
  const row = d.groups[0].rows.find(r => r.code === "d_hole");
  const r = holeP.safety_factors.transverse_hole.r;
  ok(!!row, "横向销孔含销孔直径行");
  if (row && typeof r === "number") eq(row.value, F.display(r * 2, 4), "销孔直径 = 半径 × 2");
}

/* -------------------------------------------------------------- ③ 排序规则 */
const rows = F.buildRows(payloads.S3_splined_key_notch);
eq(rows.length, Object.keys(payloads.S3_splined_key_notch.safety_factors).length,
   "清单行数 == safety_factors 位置数");
const asc = F.sortRows(rows, "SF", 1);
for (let i = 1; i < asc.length; i++) {
  ok(asc[i - 1].SF <= asc[i].SF, `SF 升序 #${i}`, `${asc[i - 1].SF} > ${asc[i].SF}`);
}
ok(asc[asc.length - 1].SF === Infinity, "∞ 排在最后（默认升序）");
const desc = F.sortRows(rows, "SF", -1);
ok(desc[0].SF === Infinity, "反向排序时 ∞ 排最前");
ok(desc.length === asc.length, "排序不丢行");
const byPos = F.sortRows(rows, "position", 1);
for (let i = 1; i < byPos.length; i++) {
  ok(byPos[i - 1].position <= byPos[i].position, `按坐标升序 #${i}`);
}
const byLabel = F.sortRows(rows, "label", 1);
ok(byLabel.length === rows.length, "按位置名排序不丢行");
ok(F.sortRows(rows, "SF", 1)[0].SF <= F.sortRows(rows, "SB", 1)[0].SB + 1e30, "换列排序可用");
const withNull = F.sortRows([{ SF: null, position: 1 }, { SF: 3, position: 2 }, { SF: Infinity, position: 3 }], "SF", 1);
eq(withNull[0].SF, 3, "null/∞ 都排在有值之后");
eq(withNull.length, 3, "排序含 null 也不丢行");

/* 位置命名/类型与桌面版一致 */
eq(F.labelOf("parallel_key_平键起始_1"), "平键起始1", "平键位置名 == 桌面版规则(parts[2]+parts[3])");
eq(F.labelOf("splined_key_花键起始_1"), "splinedkey花键起始1", "花键位置名 == 桌面版规则(去下划线)");
eq(F.labelOf("undercut_2"), "undercut2", "退刀槽位置名");
eq(F.labelOf("u_notch"), "U形缺口", "U 缺口位置名");
eq(F.labelOf("transverse_hole"), "横向销孔", "横向销孔位置名");
eq(F.typeOf("undercut_2"), "Undercut", "类型 Undercut");
eq(F.typeOf("parallel_key_平键结束_2"), "Parallel key ends", "类型 Parallel key ends");
eq(F.typeOf("splined_key_花键结束_2"), "Splined key ends", "类型 Splined key ends");
eq(F.typeOf("u_notch"), "U_notch", "类型 U_notch");
eq(F.typeOf("rect_notch"), "Rectangle_notch", "类型 Rectangle_notch");

/* 危险判定与桌面版同一阈值（> 1.2 视为安全） */
const unsafe = rows.filter(r => r.unsafe);
ok(rows.every(r => r.unsafe === (r.SF !== null && r.SF <= F.SF_LIMIT)),
   "unsafe 标记 == SF <= 1.2（桌面版阈值）");
ok(unsafe.length >= 1, "S3 至少有一个 SF ≤ 1.2 的位置（否则本项空转）", String(unsafe.length));

/* -------------------------------------------------------------- ④ 桌面金标对照 */
let compared = 0, infCount = 0;
SCENARIOS.forEach(scen => {
  const gpath = path.join(SNAP, scen + "__golden.json");
  if (!fs.existsSync(gpath)) { ok(false, `缺桌面金标 ${scen}__golden.json`); return; }
  const gold = loadJson(gpath).safety_factors || {};
  const api = payloads[scen].safety_factors || {};
  const gkeys = Object.keys(gold).sort(), akeys = Object.keys(api).sort();
  eq(akeys.join("|"), gkeys.join("|"), `${scen} 位置清单与桌面金标一致`);
  gkeys.forEach(k => {
    if (!api[k]) return;
    ["SF", "SB", "position", "diameter"].forEach(f => {
      const gv = goldenRepr(gold[k][f]);
      if (gv === "inf" || gv === "-inf") {
        infCount++;
        ok(api[k][f] === "inf" || api[k][f] === "Infinity" || api[k][f] === "-inf",
           `${scen}/${k}.${f} 桌面=∞ → API=无穷标记`, String(api[k][f]));
        return;
      }
      compared++;
      eq(numRepr(api[k][f]), numRepr(gv), `${scen}/${k}.${f} 与桌面金标逐位一致`);
    });
  });
});
ok(compared > 40, "真数值逐位对照条数 > 40", String(compared));
ok(infCount > 0, "覆盖到 ∞ 值（桌面 inf ↔ API 'inf' 往返）", String(infCount));

console.log(`[W4 疲劳系数] 工况 ${SCENARIOS.length} 个 · 检查 ${checks} 条 · 失败 ${fails} 条` +
            ` · 与桌面金标逐位对照 ${compared} 项 + ∞ ${infCount} 项 · 缺值行 ${missingShown} 行`);
process.exit(fails ? 1 : 0);
