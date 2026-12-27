#!/usr/bin/env node
// tests/test_kissoft_spectrum_preset.js —— 门 30：载荷谱分布型预设（仿 KISSsoft）
//
// 金标来源：用户 2026-10-01 提供的 KISSsoft「定义载荷谱」对话框参考表**四张**
//          · 二项分布 p=5/6、p=1/2、p=1/3（截图，逐位录入）
//          · 指数分布 p=2/3（文本逐位录入）
//          数字均为对话框里的**印刷值**（频率 12 位小数、功率/扭矩 4 位小数）。
//          这是本项目第二次用"外部软件印刷值"当金标（第一次是门 24 的文档示例 A/B）。
//
// 为什么这门的判别力在"家里"：
//   ① 反解出的规则必须**同时**命中 4 张表、共 32 个载荷级（不同 p ⇒ 不同载荷比），猜的公式撞不上；
//   ② 功率列是用**取整后**的载荷比复算的（p=1/2 第 4 级：未取整 0.8625 → 6.46875 kW ✗，
//      取整 0.863 → 6.4725 kW ✓ = 图上值），顺带证明了"KISSsoft 先按 0.1% 取整、再算扭矩/功率"；
//   ③ 两个分布**独立**反解出来的总展宽撞上同一个常数 `1 − L_min = 0.875·(1 − p)`（G 组守着）。
//
// 断言：
//   A. 载荷比：4 张表 × 8 级 = 32 个值，与 扭矩列/T_max 逐位一致（|Δ| < 1e-6）
//   B. 功率复算：用生成器**取整后**的载荷比 × P_nom，与图上功率列一致（< 5e-9）
//   C. 频率列：两族各自与金标列完全一致、合计 100%；二项列**与 p 无关**（三张表逐位相同）；
//      指数列按同一机制实现为固定列（**p=2/3 单表未验证**，此处只锁"实现不随 p 漂移"）
//   D. 分箱结构：级数、label 唯一、kT=kF=kFa、speed_rpm=null、时间/事件占比同值、占比合计=1
//   E. 退化与单级：单级应力 = 1 箱；两族 p=1/1（步长 0）= 1 箱；未知分布/非法 p = null
//   F. 接线不变量：index.html 引了 spectrum_preset.js 且在 app.js 之前；app.js 真的调它；
//      **deploy_shaftcalc.sh 的 FILES 里有它**（漏了它 = 线上永远还是旧页面）
//   G. 跨族不变量：`1 − L_min = 0.875·(1 − p)`（两族共用，容差 0.001 容 0.1% 取整）
//
// 反向自检（--selfcheck，必须报红）：
//   ① DELTA0 0.15→0.10（二项基准步长）        → A/B 必须失败
//   ② 二项步长倍数 5/6 → 1.0（抹掉顶三级压小） → A/B 必须失败
//   ③ 去掉 0.1% 取整（直接用未取整值）        → B 必须失败
//   ④ 二项频率列改一个值                      → C 必须失败
//   ⑤ N_LEVELS 8→7                            → A/D 必须失败
//   ⑥ 指数步长 EXP_STEP0 1/8 → 1/7            → A/B 必须失败
//   ⑦ 指数频率列改一个值                      → C 必须失败
// 自检自身崩溃要与"门无判别力"分开报（不许把异常记成 caught=-1）。
'use strict';
const fs = require('fs');
const path = require('path');

const ROOT = path.resolve(__dirname, '..');
const SRC_PATH = path.join(ROOT, 'frontend', 'spectrum_preset.js');
const APP_PATH = path.join(ROOT, 'frontend', 'app.js');
const HTML_PATH = path.join(ROOT, 'frontend', 'index.html');
const DEPLOY_PATH = path.join(ROOT, 'scripts', 'deploy_shaftcalc.sh');

// ---- KISSsoft 常数 ----
// ⚠️ 不是四舍五入的 9549.3，而是精确 SI 换算 60000/2π = 9549.2966：
//    7.5×9549.3/53.7 = 1333.7011 ✗ ；7.5×60000/(2π)/53.7 = 1333.7006 ✓（与图上逐位一致）
//    （本项目的引擎用国标 9550 → 1333.7989；谱只取无量纲载荷比，故这条差异不进模型）
const P_NOM = 7.5, N_NOM = 53.7, C_KISS = 60000 / (2 * Math.PI);
const T_MAX = P_NOM * C_KISS / N_NOM;                  // 1333.700635… N·m

// ---- KISSsoft 参考表（逐位录入） ----
const FAMILIES = [
  {
    kind: 'binomial', tag: '二项',
    freq: [0.0002, 0.0016, 0.028, 0.272, 2.0, 9.2, 28.0, 60.4982],   // %（三张表完全相同）
    tables: [
      { p: '5/6', kw: [7.5000, 7.4400, 7.3125, 7.1550, 6.9675, 6.7800, 6.5925, 6.4050],
                  T:  [1333.7006, 1323.0310, 1300.3581, 1272.3504, 1239.0079, 1205.6654, 1172.3229, 1138.9803] },
      { p: '1/2', kw: [7.5000, 7.3125, 6.9375, 6.4725, 5.9100, 5.3475, 4.7850, 4.2225],
                  T:  [1333.7006, 1300.3581, 1233.6731, 1150.9837, 1050.9561, 950.9286, 850.9010, 750.8735] },
      { p: '1/3', kw: [7.5000, 7.2525, 6.7500, 6.1275, 5.3775, 4.6275, 3.8775, 3.1275],
                  T:  [1333.7006, 1289.6885, 1200.3306, 1089.6334, 956.2634, 822.8933, 689.5232, 556.1532] }
    ]
  },
  {
    kind: 'exponential', tag: '指数',
    freq: [0.0002, 0.001, 0.0064, 0.034, 0.2, 1.1, 6.16, 92.4984],  // %（另一条固定列）
    tables: [
      { p: '2/3', kw: [7.5000, 7.1850, 6.8775, 6.5625, 6.2475, 5.9400, 5.6250, 5.3100],
                  T:  [1333.7006, 1277.6852, 1223.0035, 1166.9881, 1110.9726, 1056.2909, 1000.2755, 944.2601] }
    ]
  }
];
const ALL_TABLES = [];                                  // 展平成 {kind, tag, p, kw, T}
FAMILIES.forEach(f => f.tables.forEach(t => ALL_TABLES.push(Object.assign({ kind: f.kind, tag: f.tag }, t))));

function loadMod(src) {
  const mod = { exports: null };
  new Function('module', src + '\n;module.exports = SpectrumDist;')(mod, mod.exports);
  if (!mod.exports) throw new Error('加载 spectrum_preset.js 失败：SpectrumDist 未定义');
  return mod.exports;
}

// ---------------------------------------------------------------- 断言实现
function checkA(mod) {                                   // 载荷比 vs 扭矩列
  const bad = [];
  ALL_TABLES.forEach(t => {
    const lv = mod.levels(t.kind, mod.parseP(t.p));
    if (lv.length !== t.T.length) { bad.push(t.tag + ' p=' + t.p + ' 级数 ' + lv.length + ' ≠ ' + t.T.length); return; }
    t.T.forEach((T, i) => {
      const ratio = T / T_MAX;
      if (Math.abs(ratio - lv[i]) > 1e-6) {
        bad.push(t.tag + ' p=' + t.p + ' 第' + (i + 1) + '级：表载荷比 ' + ratio.toFixed(6) + ' ≠ 生成 ' + lv[i]);
      }
    });
  });
  return bad;
}

function checkB(mod) {                                   // 功率复算（用取整后载荷比）
  const bad = [];
  ALL_TABLES.forEach(t => {
    const lv = mod.levels(t.kind, mod.parseP(t.p));
    t.kw.forEach((kw, i) => {
      const calc = lv[i] * P_NOM;                        // 转速恒定 ⇒ P = L·P_nom
      if (Math.abs(calc - kw) > 5e-9) {
        bad.push(t.tag + ' p=' + t.p + ' 第' + (i + 1) + '级：图上功率 ' + kw.toFixed(4) + ' ≠ 复算 ' + calc.toFixed(4) +
                 '（差 ' + (calc - kw).toFixed(5) + '）');
      }
    });
  });
  return bad;
}

function checkC(mod) {                                   // 频率列
  const bad = [];
  FAMILIES.forEach(f => {
    const got = mod.freqColumn(f.kind);
    if (got.length !== f.freq.length) { bad.push(f.tag + ' 频率列长度 ' + got.length + ' ≠ ' + f.freq.length); return; }
    got.forEach((v, i) => {
      if (Math.abs(v - f.freq[i]) > 1e-12) bad.push(f.tag + ' 频率列第' + (i + 1) + '项 ' + v + ' ≠ 金标 ' + f.freq[i]);
    });
    const s = got.reduce((a, b) => a + b, 0);
    if (Math.abs(s - 100) > 1e-9) bad.push(f.tag + ' 频率列合计 ' + s + ' ≠ 100');
    got.forEach((v, i) => { if (v < 0) bad.push(f.tag + ' 频率列第' + (i + 1) + '项为负'); });
    // 频率列不得随 p 漂移（**分布类型定列、p 只缩载荷**）：
    //   二项：三张表逐位相同 ⇒ KISSsoft 的事实（强证据）
    //   指数：只有 p=2/3 一张表 ⇒ 这里锁的是"实现不漂移"，不是 KISSsoft 的行为（假设，待第二张表）
    const ref = mod.buildBins(f.kind, f.tables[0].p).map(b => b.time_share).join(',');
    f.tables.map(t => t.p).forEach(p => {
      const one = mod.buildBins(f.kind, p).map(b => b.time_share).join(',');
      if (one !== ref) bad.push(f.tag + ' p=' + p + ' 的占比与 p=' + f.tables[0].p + ' 不同');
    });
  });
  return bad;
}

function checkD(mod) {                                   // 分箱结构
  const bad = [];
  ALL_TABLES.forEach(t => {
    const bins = mod.buildBins(t.kind, t.p);
    if (bins.length !== 8) { bad.push(t.tag + ' p=' + t.p + ' 分箱数 ' + bins.length + ' ≠ 8'); return; }
    const labels = new Set();
    let sum = 0;
    bins.forEach((b, i) => {
      if (labels.has(b.label)) bad.push(t.tag + ' p=' + t.p + ' 第' + (i + 1) + '箱 label 重复：' + b.label);
      labels.add(b.label);
      if (!(b.k_torque === b.k_force && b.k_force === b.k_axial)) bad.push(t.tag + ' p=' + t.p + ' 第' + (i + 1) + '箱 kT/kF/kFa 不等（应整级缩放）');
      if (b.speed_rpm !== null) bad.push(t.tag + ' p=' + t.p + ' 第' + (i + 1) + '箱 speed_rpm 非 null（KISSsoft 转速恒定）');
      if (b.event_share !== b.time_share) bad.push(t.tag + ' p=' + t.p + ' 第' + (i + 1) + '箱 时间/事件占比不同值');
      if (b.hours !== null || b.events !== null || b.cycles_bending !== null || b.cycles_torsion !== null) {
        bad.push(t.tag + ' p=' + t.p + ' 第' + (i + 1) + '箱 循环数应留空（自动换算）');
      }
      sum += b.time_share;
    });
    if (Math.abs(sum - 1) > 1e-9) bad.push(t.tag + ' p=' + t.p + ' 占比合计 ' + sum + ' ≠ 1');
  });
  return bad;
}

function checkE(mod) {                                   // 退化与单级
  const bad = [];
  const one = mod.buildBins('single', null);
  if (!one || one.length !== 1) bad.push('单级应力应为 1 箱，实得 ' + (one ? one.length : 'null'));
  else if (!(one[0].k_torque === 1 && one[0].time_share === 1)) bad.push('单级应力箱应为 载荷比 1.0 / 占比 100%');
  ['binomial', 'exponential'].forEach(k => {
    const deg = mod.buildBins(k, '1/1');
    if (!deg || deg.length !== 1) bad.push(k + ' p=1/1（步长 0）应退化为 1 箱，实得 ' + (deg ? deg.length : 'null'));
  });
  if (mod.buildBins('nonsense', '1/2') !== null) bad.push('未知分布类型应返回 null（不允许静默生成）');
  if (mod.buildBins('binomial', '2/0') !== null) bad.push('非法 p 应返回 null');
  if (mod.buildBins('exponential', 'x/y') !== null) bad.push('非法 p 应返回 null（指数）');
  return bad;
}

function checkF() {                                      // 接线不变量（防"加了但没接上"）
  const bad = [];
  const html = fs.readFileSync(HTML_PATH, 'utf8');
  const app = fs.readFileSync(APP_PATH, 'utf8');
  const deploy = fs.readFileSync(DEPLOY_PATH, 'utf8');
  // ⚠️ 必须用**完整 script 标签**定位，不能用裸 indexOf("app.js")：
  //    注释里写了"必须在 app.js 之前加载"这句话，裸 indexOf 会命中注释 → 自己把自己判红（误报）。
  const iPre = html.indexOf('<script src="spectrum_preset.js">');
  const iApp = html.indexOf('<script src="app.js">');
  if (iPre < 0) bad.push('index.html 未引用 spectrum_preset.js');
  else if (iApp >= 0 && iPre > iApp) bad.push('spectrum_preset.js 必须在 app.js **之前**加载');
  if (!/SpectrumDist\s*\.\s*buildBins/.test(app)) bad.push('app.js 未调用 SpectrumDist.buildBins（UI 与生成器脱钩）');
  if (!/spectrum_preset\.js/.test(deploy)) bad.push('scripts/deploy_shaftcalc.sh 的 FILES 未列出 spectrum_preset.js（线上不会更新）');
  if (!/dist_mode/.test(html) || !/dist_p/.test(html)) bad.push('index.html 缺少 dist_mode / dist_p 两个联动下拉');
  return bad;
}

function checkG(mod) {                                   // 跨族不变量：总展宽 = 0.875·(1−p)
  const bad = [];
  FAMILIES.forEach(f => f.tables.forEach(t => {
    const lv = mod.levels(f.kind, mod.parseP(t.p));
    const p = mod.parseP(t.p);
    const depth = 1 - lv[lv.length - 1];
    const want = 0.875 * (1 - p);
    if (Math.abs(depth - want) > 0.001) {                // 容差 0.001 容 0.1% 取整
      bad.push(f.tag + ' p=' + t.p + '：总展宽 ' + depth.toFixed(6) + ' ≠ 0.875(1−p) = ' + want.toFixed(6));
    }
  }));
  // 两族必须共用同一个前系数（这是"两族独立反解撞上同一常数"的护栏）
  if (Math.abs(mod.DELTA0 * 35 / 6 - 0.875) > 1e-12) {
    bad.push('二项 Δ0·Σ倍数 = ' + (mod.DELTA0 * 35 / 6) + ' ≠ 0.875（与指数族的 EXP_STEP0·7 不再同源）');
  }
  if (Math.abs(mod.EXP_STEP0 * 7 - 0.875) > 1e-12) {
    bad.push('指数 EXP_STEP0·7 = ' + (mod.EXP_STEP0 * 7) + ' ≠ 0.875（与二项族不再同源）');
  }
  return bad;
}

function run(mod) {
  const res = [['A. 载荷比 vs KISSsoft 扭矩列（4 表 × 8 级 = 32 个值，|Δ|<1e-6）', checkA(mod)],
               ['B. 功率复算（取整后载荷比 × P_nom，与图上印刷值一致）', checkB(mod)],
               ['C. 频率列（两族各自固定列、合计 100%、不随 p 漂移）', checkC(mod)],
               ['D. 分箱结构（级数/label/kT=kF=kFa/转速 null/占比合计 1）', checkD(mod)],
               ['E. 退化与单级（单级 1 箱 / 两族 p=1/1 退化 1 箱 / 未知与非法 p = null）', checkE(mod)],
               ['F. 接线不变量（index.html 引用顺序 / app.js 真调 / 部署清单）', checkF()],
               ['G. 跨族不变量（总展宽 = 0.875·(1−p)；两族共用同一前系数）', checkG(mod)]];
  let pass = 0, fail = 0;
  res.forEach(([name, bad]) => {
    if (!bad.length) { console.log('  ✅ ' + name); pass++; }
    else { console.log('  ❌ ' + name); bad.slice(0, 6).forEach(s => console.log('       · ' + s)); fail++; }
  });
  return { pass: pass, fail: fail };
}

function main() {
  const src = fs.readFileSync(SRC_PATH, 'utf8');

  if (!process.argv.includes('--selfcheck')) {
    console.log('================ 门 30：载荷谱分布型预设（KISSsoft 外部金标） ================');
    const mod = loadMod(src);
    console.log('  KISSsoft 常数：T_max = 7.5·(60000/2π)/53.7 = ' + T_MAX.toFixed(4) + ' N·m');
    console.log('  二项 p=1/2 载荷比：' + mod.levels('binomial', 0.5).map(x => x.toFixed(3)).join(' / '));
    console.log('  指数 p=2/3 载荷比：' + mod.levels('exponential', 2 / 3).map(x => x.toFixed(3)).join(' / '));
    console.log('  频率列（%，族内固定、与 p 无关）：二项 ' + FAMILIES[0].freq.join(' / '));
    console.log('                                    指数 ' + FAMILIES[1].freq.join(' / '));
    const r = run(mod);
    if (r.fail) { console.log('\n❌ 门 30 失败'); process.exit(1); }
    console.log('\n🎉 门 30 通过（' + r.pass + '/' + r.pass + '）—— 4 张 KISSsoft 参考表逐位命中');
    return;
  }

  console.log('================ 门 30 反向自检 ================');
  const muts = [];
  muts.push(['变异①：DELTA0 0.15 → 0.10',
             src.replace(/DELTA0\s*=\s*0\.15/, 'DELTA0     = 0.10')]);
  muts.push(['变异②：二项步长倍数 5/6 → 1.0（抹掉顶三级压小）',
             src.replace(/1 \/ 3, 2 \/ 3, 5 \/ 6/, '1 / 3, 2 / 3, 1.0')]);
  muts.push(['变异③：去掉 0.1% 取整（直接用未取整值）',
             src.replace(/return raw\.map\(snap01\);/, 'return raw;')]);
  // ⚠️ 变异必须锚定**代码行**：频率列那串数字在文件头注释里也出现了一次，
  //    裸 `replace(/0\.272, 2\.0, 9\.2/)` 会改到注释 → 行为不变 → 自检假绿（本门实测踩过）。
  muts.push(['变异④：二项频率列第 5 项 2.0 → 3.0',
             src.replace(/(var FREQ_PCT\s*=\s*)\[[^\]]*\]/,
                         '$1[0.0002, 0.0016, 0.028, 0.272, 3.0, 9.2, 28.0, 60.4982]')]);
  muts.push(['变异⑤：N_LEVELS 8 → 7',
             src.replace(/N_LEVELS\s*=\s*8/, 'N_LEVELS   = 7')]);
  muts.push(['变异⑥：指数步长 EXP_STEP0 1/8 → 1/7',
             src.replace(/EXP_STEP0\s*=\s*1 \/ 8/, 'EXP_STEP0 = 1 / 7')]);
  muts.push(['变异⑦：指数频率列第 7 项 6.16 → 6.0',
             src.replace(/(var FREQ_PCT_EX = )\[[^\]]*\]/,
                         '$1[0.0002, 0.001, 0.0064, 0.034, 0.2, 1.1, 6.0, 92.4984]')]);

  let caught = 0;
  muts.forEach(([name, msrc]) => {
    try {
      if (msrc === src) { console.log('  ⚠️  「' + name + '」变异没生效（源码文本变了，请更新自检）'); return; }
      const r = run(loadMod(msrc));
      if (r.fail > 0) { caught++; console.log('  ✅ 「' + name + '」被抓到（报红 ' + r.fail + ' 条断言）'); }
      else { console.log('  ❌ 「' + name + '」未被抓到 → 该断言无判别力'); }
    } catch (e) {
      console.log('  ❌ 自检**自身**崩溃（不等于门无判别力，请先修自检）：' + (e && e.stack ? e.stack : e));
      process.exit(2);
    }
  });
  if (caught !== muts.length) { console.log('\n❌ 反向自检失败（' + caught + '/' + muts.length + '）'); process.exit(1); }
  console.log('\n🎉 反向自检通过（' + caught + '/' + muts.length + ' 全部被抓到）→ 断言有判别力');
}

main();
