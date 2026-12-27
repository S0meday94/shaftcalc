#!/usr/bin/env node
// tests/test_table_layout.js —— 门 29：表格列对齐不变量（表格必须是真 table）
//
// 事故原形（2026-10-01 用户报「第 ⑨ 步三个表格列名与下方内容对应有偏移」）：
//   style.css:44 的 `.out { display:flex; flex-direction:column; … }` 本意是**输出容器**
//   （`<section class="out">`），但表格上也有 `out` 这个修饰（`class="tbl out"` = "输出表"）
//   ⇒ 表格被设成 flex，thead/tbody 各自成盒、**列宽各算各的** ⇒ 表头与表体错位。
//   实测（浏览器量测）：三个表偏移 190 / 118 / 121 px；改回 display:table 后 0 px。
//
//   ⚠️ 排查教训：第一眼怀疑的是移动端媒体查询里的 `display:block`（注释与代码还互相矛盾），
//   但**量测推翻了假设** —— 注入 display:block 反而对齐。别凭代码猜，先量。
//
// 本门断言（纯文本/结构级，不需要浏览器）：
//   A. 凡是**按元素锁定到表格**的规则（`table.tbl` / `table.tbl.X` …）不得把 display 设成
//      table 系以外的值（`display:table` / `inline-table` 允许）
//   B. index.html 里每个 `<table class="tbl|rows …">` 都必须紧跟横滚容器
//      （`class="scroll"` / `class="tscroll"`）—— 横滚交给容器，不是拆表
//   C. **类名冲突锁**：对任何出现在某个 `<table class=…>` 里的类名，凡有规则给它设 display，
//      该规则必须出现在 `.tbl{display:table}` **锁之前**（同优先级后者胜 ⇒ 锁赢）
//
// 反向自检（--selfcheck，必须报红）：
//   ① CSS 注入 `table.tbl{display:block}`        → A 必须失败
//   ② CSS 末尾追加 `.tbl{display:flex}`          → C 必须失败（锁被后置规则压过）
//   ③ 拆掉 index.html 里第一个 .tscroll 包装      → B 必须失败
//   自检自身崩溃要与"门无判别力"分开报（本项目踩过：except 把异常记成 caught=-1）。
'use strict';
const fs = require('fs');
const path = require('path');

const ROOT = path.resolve(__dirname, '..');
const CSS_PATH = path.join(ROOT, 'frontend', 'style.css');
const HTML_PATH = path.join(ROOT, 'frontend', 'index.html');
const TABLE_TAG = /<table[^>]*class="(tbl|rows)[^"]*"/;

function tableClassTokens(htmlText) {
  const toks = new Set();
  const re = /<table[^>]*class="([^"]*)"/g;
  let m;
  while ((m = re.exec(htmlText)) !== null) m[1].split(/\s+/).filter(Boolean).forEach(t => toks.add(t));
  return toks;
}

function rules(cssTextRaw) {                     // [{sel, block, at}]
  // 先把注释替换成**等长**空格：否则注释会被当成选择器文本（`/* … */\n.tbl {` 匹配不到 `.tbl`），
  // 而且等长替换能保住 at（字节偏移）用于"锁是否在后面"的比较。
  const cssText = cssTextRaw.replace(/\/\*[\s\S]*?\*\//g, m => ' '.repeat(m.length));
  const out = [];
  const re = /([^{}]*)\{([^{}]*)\}/g;
  let m;
  while ((m = re.exec(cssText)) !== null) {
    out.push({ sel: m[1].split('}').pop(), block: m[2], at: m.index });
  }
  return out;
}

const TABLEISH = /display\s*:\s*(table|inline-table)\b/;
const HAS_DISPLAY = /display\s*:/;

// A. 按元素锁定到表格的规则：display 只能是 table 系
function checkA(cssText) {
  const bad = [];
  rules(cssText).forEach(r => {
    r.sel.split(',').forEach(part => {
      const s = part.trim();
      if (/[\s>+~]/.test(s)) return;                       // 后代/子组合器 → 针对单元格，放行
      if (!/^table\.[\w.\-]*\b(tbl|rows)\b/.test(s)) return;
      if (HAS_DISPLAY.test(r.block) && !TABLEISH.test(r.block)) {
        bad.push(s + ' { ' + r.block.trim().replace(/\s+/g, ' ') + ' }');
      }
    });
  });
  return bad;
}

// B. 每个表格都要有横滚容器
function checkB(htmlText) {
  const lines = htmlText.split('\n');
  const bad = [];
  for (let i = 0; i < lines.length; i++) {
    if (!TABLE_TAG.test(lines[i])) continue;
    let j = i - 1;
    while (j >= 0 && !lines[j].trim()) j--;
    const prev = j >= 0 ? lines[j] : '';
    if (!/class="(scroll|tscroll)"/.test(prev)) bad.push('第 ' + (i + 1) + ' 行: ' + lines[i].trim().slice(0, 70));
  }
  return bad;
}

// C. 类名冲突锁：表格用到的类名若有 display 规则，必须在 .tbl 锁之前
function checkC(cssText, htmlText) {
  const toks = tableClassTokens(htmlText);
  const rs = rules(cssText);
  // 锁 = 给 .tbl 本体声明 display:table 的最后一条规则
  let lockAt = -1;
  rs.forEach(r => {
    if (r.sel.split(',').some(p => /^\.tbl$/.test(p.trim()) || /^table\.tbl$/.test(p.trim()))
        && TABLEISH.test(r.block)) lockAt = Math.max(lockAt, r.at);
  });
  if (lockAt < 0) return ['缺少 `.tbl{display:table}` 锁（表格对齐全靠它压过通用容器类）'];
  const bad = [];
  rs.forEach(r => {
    if (!HAS_DISPLAY.test(r.block) || TABLEISH.test(r.block)) return;
    if (r.at === lockAt) return;
    r.sel.split(',').forEach(part => {
      const s = part.trim();
      let tok = null;
      if (/^\.[\w\-]+$/.test(s)) tok = s.slice(1);                    // 裸类名，如 .out
      else if (/^table\.[\w\-]+$/.test(s)) tok = s.slice(7);          // table.xxx
      if (!tok || !toks.has(tok)) return;                             // 不是表格用到的类名 → 无关
      if (r.at > lockAt) bad.push(s + '（第 ' + (r.at) + ' 字节）声明了 display 却在锁之后 → 会压过锁');
    });
  });
  return bad;
}

function run(cssText, htmlText) {
  const a = checkA(cssText), b = checkB(htmlText), c = checkC(cssText, htmlText);
  let pass = 0, fail = 0;
  console.log('  A. 按元素锁定表格的规则：display 只能是 table 系');
  if (!a.length) { console.log('     ✅ 无违规'); pass++; } else { a.forEach(s => console.log('     ❌ ' + s)); fail++; }
  console.log('  B. 每个 tbl/rows 表格都紧跟横滚容器（.scroll / .tscroll）');
  if (!b.length) { console.log('     ✅ 全部已包容器'); pass++; } else { b.forEach(s => console.log('     ❌ 缺容器 ' + s)); fail++; }
  console.log('  C. 类名冲突锁：表格用到的类名的 display 规则必须在 .tbl 锁之前');
  if (!c.length) { console.log('     ✅ 锁有效（无后置冲突规则）'); pass++; } else { c.forEach(s => console.log('     ❌ ' + s)); fail++; }
  return { pass: pass, fail: fail };
}

function main() {
  const css = fs.readFileSync(CSS_PATH, 'utf8');
  const html = fs.readFileSync(HTML_PATH, 'utf8');

  if (!process.argv.includes('--selfcheck')) {
    console.log('================ 门 29：表格列对齐不变量 ================');
    const r = run(css, html);
    if (r.fail) { console.log('\n❌ 门 29 失败'); process.exit(1); }
    console.log('\n🎉 门 29 通过（' + r.pass + '/' + r.pass + '）');
    return;
  }

  console.log('================ 门 29 反向自检 ================');
  const mutations = [
    ['变异①：CSS 注入 table.tbl{display:block}', css + '\ntable.tbl{display:block}\n', html, 'A'],
    ['变异②：CSS 末尾追加 .tbl{display:flex}（压过锁）', css + '\n.tbl{display:flex}\n', html, 'C'],
    ['变异③：拆掉一个 .tscroll 包装', css, html.split('\n').filter(l => !/<div class="tscroll">/.test(l) ? true : (l.indexOf('<div class="tscroll">') < 0)).join('\n'), 'B'],
  ];
  let caught = 0;
  for (const [name, mc, mh, which] of mutations) {
    try {
      const r = run(mc, mh);
      if (r.fail > 0) { caught++; console.log('  ✅ 「' + name + '」被抓到（报红 ' + r.fail + ' 条，期望卡在 ' + which + '）'); }
      else { console.log('  ❌ 「' + name + '」未被抓到 → 该断言无判别力'); }
    } catch (e) {
      console.log('  ❌ 自检**自身**崩溃（不等于门无判别力，请先修自检）：' + (e && e.stack ? e.stack : e));
      process.exit(2);
    }
  }
  if (caught !== 3) { console.log('\n❌ 反向自检失败（' + caught + '/3）'); process.exit(1); }
  console.log('\n🎉 反向自检通过（3/3 全部被抓到）→ 断言有判别力');
}

main();
