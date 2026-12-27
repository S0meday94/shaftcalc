#!/usr/bin/env node
/**
 * 门 23 —— 工作流步条配色不变量（2026-10-01「选了没变色」事故的护栏）
 *
 * 事故原形：Step 3 给「未计算的结果步」加了 `.stepbtn.pend{opacity:.5}` —— 整块降透明度。
 *   ① 白底被压成灰，和「未选中=白」直接打架；
 *   ② 默认落地页就是第 8 步（疲劳系数，pend），一点进去当前步就是 `on pend`，
 *      橘黄被压成 rgba(245,158,11,.5) 叠在深色底栏上 → 实测看着像暗褐色，
 *      用户报「当前选中选项卡并没有变色」。查了半天 CSS 其实早就生效了。
 *   → 教训：高亮类(.on)必须免疫任何"变淡"手段；变淡只能作用于文字/徽标，不能作用于按钮本身。
 *
 * 本门是纯文本断言（不起浏览器），跑法：
 *   node tests/test_stepbar_style.js              # 验真实的 frontend/style.css
 *   node tests/test_stepbar_style.js --selfcheck  # 变异自检：拆掉每条不变量必须报红
 */
'use strict';
const fs = require('fs');
const path = require('path');

const PROJ = path.resolve(__dirname, '..');
const CSS = process.argv.includes('--css')
  ? process.argv[process.argv.indexOf('--css') + 1]
  : path.join(PROJ, 'frontend', 'style.css');

// ---------- 极简 CSS 解析：去注释 → 拆规则 → {selector, decls} ----------
function parseRules(text) {
  const out = [];
  const css = text.replace(/\/\*[\s\S]*?\*\//g, ''); // 去注释（否则注释里的例子会被当真）
  // 丢掉 @media/@supports 外壳，但保留其中规则（选择器文本能区分）
  const body = css.replace(/@[a-z-]+[^{]*\{/gi, '');
  for (const chunk of body.split('}')) {
    const i = chunk.indexOf('{');
    if (i < 0) continue;
    const selector = chunk.slice(0, i).trim();
    if (!selector || selector.startsWith('@')) continue;
    const decls = {};
    for (const d of chunk.slice(i + 1).split(';')) {
      const j = d.indexOf(':');
      if (j < 0) continue;
      decls[d.slice(0, j).trim().toLowerCase()] = d.slice(j + 1).trim();
    }
    out.push({ selector, decls });
  }
  return out;
}

const last = s => s.split(/\s+/).pop();
const isBtn = sel => /\.stepbtn(?![\w-])/.test(last(sel));      // 规则作用在按钮本身
const has = (sel, cls) => new RegExp(`\\.${cls}(?![\\w-])`).test(last(sel));
const isOrange = v => /#f59e0b|245\s*,\s*158\s*,\s*11/i.test(v);
const isWhite = v => /#fff(f{3})?\b|#ffffff|rgb\(\s*255\s*,\s*255\s*,\s*255\s*\)|^white$/i.test(v);
const isBlue = v => /#3b82f6|59\s*,\s*130\s*,\s*246/i.test(v);

function check(text) {
  const rules = parseRules(text);
  const bad = [];
  const find = fn => rules.filter(fn);

  // ① 基础 .stepbtn 必须是白底（未选中=白）
  const base = find(r => last(r.selector) === '.stepbtn');
  if (!base.length) bad.push('找不到基础规则 .stepbtn');
  else {
    const bg = base[0].decls['background'] || base[0].decls['background-color'];
    if (!bg) bad.push('.stepbtn 未声明 background（未选中必须白底）');
    else if (!isWhite(bg)) bad.push(`.stepbtn 底色不是白色：${bg}（未选中必须白底）`);
  }

  // ② 当前步 .stepbtn.on 必须是橘黄（含浅色主题显式覆盖）
  const onBtns = find(r => isBtn(r.selector) && has(r.selector, 'on'));
  if (!onBtns.length) bad.push('找不到作用在按钮上的 .stepbtn.on 规则');
  for (const r of onBtns) {
    const bg = r.decls['background'] || r.decls['background-color'];
    if (bg && !isOrange(bg)) bad.push(`${r.selector} 的底色不是橘黄：${bg}`);
  }
  if (!onBtns.some(r => isOrange(r.decls['background'] || r.decls['background-color'] || '')))
    bad.push('没有任何 .stepbtn.on 规则给出橘黄底（当前选中=橘黄）');
  if (!onBtns.some(r => /data-theme="light"/.test(r.selector) &&
        isOrange(r.decls['background'] || r.decls['background-color'] || '')))
    bad.push('缺"橘黄色"的 html[data-theme="light"] .stepbtn.on 覆盖 —— 浅色主题的 html[...] .stepbtn 权重更高，不显式覆盖会变回灰字');

  // ③ 步条相关规则里不许再出现蓝色（旧的选中态）
  for (const r of find(r => /\.stepbtn/.test(r.selector))) {
    for (const [k, v] of Object.entries(r.decls)) {
      if (/color|background|border|shadow/.test(k) && isBlue(v))
        bad.push(`${r.selector} 残留蓝色 ${k}:${v}（选中态已改为橘黄）`);
    }
  }

  // ④ 禁止整块 opacity —— 事故根因：变淡只能作用于文字/徽标
  for (const r of find(r => /\.stepbtn/.test(r.selector))) {
    const op = r.decls['opacity'];
    if (op !== undefined && parseFloat(op) < 1 && isBtn(r.selector))
      bad.push(`${r.selector} 给按钮整块 opacity:${op} —— 会把白底压成灰、把橘黄压成暗褐（事故原形）`);
  }

  // ⑤ .done 的绿色徽标必须 :not(.on)，否则会盖掉当前步的橘黄/白徽标
  const doneNum = find(r => /\.stepbtn\.done[^,]*\.num/.test(r.selector));
  if (!doneNum.length) bad.push('找不到 .stepbtn.done .num 规则（已完成步的绿色徽标）');
  for (const r of doneNum)
    if (!/:not\(\.on\)/.test(r.selector))
      bad.push(`${r.selector} 缺 :not(.on) —— 与 .on .num 同权重且更靠后，会盖掉当前步徽标`);

  // ⑥ "未计算的结果步"必须仍有提示，但只能是淡文字（不能靠压透明度）
  const pendCue = find(r => /\.stepbtn\.pend/.test(r.selector) && r.decls['color'])
    .filter(r => !isBtn(r.selector));
  if (!pendCue.length) bad.push('找不到 .stepbtn.pend 的淡文字提示（未计算的结果步就完全区分不出来了）');

  // ⑦ 当前步落在"未计算"的结果步上时，文字/徽标必须补偿回正常选中态
  //    （按钮底色不需要补偿：pend 已经不碰底色了，.on 的橘黄直接生效）
  // 注意：必须用 last(selector) 判定生效对象 —— 直接 /\.(lab|st)/ 会被 `.stepbtn`
  //       自带的 ".st" 命中（".stepbtn".match(/\.st/) 为真），断言会形同虚设（自检抓到过）。
  const pendOnComp = find(r => /\.pend/.test(r.selector) && /\.on/.test(r.selector) && !isBtn(r.selector));
  const fixText = pendOnComp.some(r => r.decls['color'] && /\.(lab|st)(?![\w-])/.test(last(r.selector)));
  const fixNum = pendOnComp.some(r => (r.decls['background'] || r.decls['background-color']) && /\.num(?![\w-])/.test(last(r.selector)));
  if (!fixText) bad.push('缺 .stepbtn.pend.on 的文字色补偿 —— 当前步的标题会被 .pend 的淡灰字压住，橘黄底上糊成一片');
  if (!fixNum) bad.push('缺 .stepbtn.pend.on 的徽标补偿 —— .pend .num 与 .on .num 同权重且更靠后，会盖掉当前步的白色/橘黄徽标');

  // ⑧ 步间连线在白底之间要看得见（太深/太浅都会糊）
  const link = find(r => /\.stepbtn.*::after/.test(r.selector) && r.decls['background']);
  if (!link.length) bad.push('找不到步间连线规则');
  else if (/#334155|#1e293b/i.test(link[0].decls['background']))
    bad.push(`步间连线 ${link[0].decls['background']} 与底栏同色，白底步条之间看不见`);

  return bad;
}

// ---------- 主流程 ----------
const css = fs.readFileSync(CSS, 'utf8');
const selfcheck = process.argv.includes('--selfcheck');

if (!selfcheck) {
  const bad = check(css);
  console.log(`[工作流步条配色] 规则 ${parseRules(css).length} 条 · 失败 ${bad.length} 条`);
  for (const b of bad) console.log('  ❌ ' + b);
  if (!bad.length) console.log('  ✅ 未选中=白底 / 当前=橘黄 / 变淡只作用于文字 / 浅色主题已覆盖');
  process.exit(bad.length ? 1 : 0);
}

// 变异自检：每条不变量被拆掉，本门都必须报红
const mutations = [
  ['把"未计算步"的淡文字改回整块 opacity:.5（事故原形）',
    c => c.replace('.stepbtn.pend .lab', '.stepbtn.pend{opacity:.5}\n.stepbtn.pend .lab')],
  ['.done .num 去掉 :not(.on)（done 盖掉当前步徽标）',
    c => c.replace(/\.stepbtn\.done:not\(\.on\) \.num/g, '.stepbtn.done .num')],
  ['基础 .stepbtn 白底改回透明（未选中不再是白色）',
    c => c.replace('border:1px solid #e2e8f0;background:#fff;color:#334155',
                   'border:1px solid transparent;background:transparent;color:#94a3b8')],
  ['橘黄改回蓝色（选中态退回旧样式）',
    c => c.replace(/background:#f59e0b/g, 'background:rgba(59,130,246,.18)')],
  ['删掉浅色主题的 .stepbtn.on 覆盖（浅色下被 html[...] .stepbtn 权重压掉）',
    c => c.replace('html[data-theme="light"] .stepbtn.on{background:#f59e0b;border-color:#d97706;color:#3b2600}',
                   'html[data-theme="light"] .stepbtn.on{color:#1d4ed8}')],
  ['删掉 .stepbtn.pend.on 的文字补偿（当前步标题被淡灰字压住）',
    c => c.replace(/^\.stepbtn\.pend\.on \.lab.*$/gm, '')],
  ['删掉 .stepbtn.pend.on 的徽标补偿（.pend .num 盖掉当前步徽标）',
    c => c.replace(/^\.stepbtn\.pend\.on \.num.*$/gm, '')],
];

let caught = 0, missed = [];
mutations.forEach(([name, fn], i) => {
  const mutated = fn(css);
  if (mutated === css) { missed.push(`${i + 1}. ${name} —— 变异没生效（锚点没匹配上，自检本身失效）`); return; }
  const bad = check(mutated);
  if (bad.length) { caught++; console.log(`  ✅ ${name} → 本门报红（${bad.length} 条）`); }
  else missed.push(`${i + 1}. ${name} → 本门仍通过（护栏无效）`);
});

console.log('');
if (missed.length) {
  for (const m of missed) console.log('  ❌ ' + m);
  console.log(`\n门 23 反向自检失败（${caught}/${mutations.length}）`);
  process.exit(1);
}
console.log(`门 23 反向自检通过（${caught}/${mutations.length} 变异均被抓住）`);
