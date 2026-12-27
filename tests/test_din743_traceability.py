# tests/test_din743_traceability.py
"""P1-03 / SC-008：DIN 743 公式溯源表的一致性门 —— 门 43

不是"文档存在就算过"：本门把映射表里引用的**代码位置 / 测试文件 / 标记**逐项落地核对，
防止表里写了个不存在的函数或把未核对条款写成已核对。

检查：
  1. `docs/DIN743公式与代码映射表.md` 存在，含 4 个必需列（计算内容/实现位置/标准来源/验证案例）；
  2. 表内反引号引用的 `path.py::symbol` 全部真实存在（文件在、符号在该文件里出现）；
  3. 引用的 `tests/…` 文件存在；
  4. **禁止伪条款**：每一条提到 `DIN 743-<n>` 的行必须带「已核」或「待原文核对」标记；
  5. 至少 10 行标待核（说明没有假装全部核对过），且边界声明（不能替代签核）在位；
  6. 关键计算域全覆盖：尺寸效应、缺口 α、应力 σ_mv、疲劳安全系数、DIN 743-4 载荷谱、DIN 509 退刀槽。
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
DOC = os.path.join(REPO, "docs", "DIN743公式与代码映射表.md")

fail = 0
checks = 0


def ok(cond, msg, extra=None):
    global fail, checks
    checks += 1
    if not cond:
        fail += 1
        print(f"  ❌ {msg}" + ("" if extra is None else f"  → {extra}"))


def main():
    ok(os.path.isfile(DOC), "docs/DIN743公式与代码映射表.md 存在", DOC)
    if not os.path.isfile(DOC):
        print(f"\n[DIN743 公式溯源] 检查 {checks} 条 · 失败 {fail} 条")
        return 1
    text = open(DOC, encoding="utf-8").read()
    lines = text.splitlines()

    # ---- 1. 必需列 ----
    for col in ("计算内容", "实现位置", "标准来源", "验证"):
        ok(col in text, f"表头含「{col}」列")

    # ---- 2. 代码位置真实存在（`path.py::symbol` 或 `path.py`） ----
    refs = re.findall(r"`([A-Za-z0-9_./\u4e00-\u9fff-]+\.py)(?:::([A-Za-z0-9_]+))?`", text)
    ok(len(refs) >= 12, "至少引用 12 处 .py 实现位置", len(refs))
    missing_files, missing_syms = [], []
    for path, sym in refs:
        full = os.path.join(REPO, path)
        if not os.path.isfile(full):
            missing_files.append(path)
            continue
        if sym:
            src = open(full, encoding="utf-8", errors="ignore").read()
            # 函数/类定义 或 作为名字出现（如方法、字典键、注释提及）
            if not re.search(r"\b" + re.escape(sym) + r"\b", src):
                missing_syms.append(f"{path}::{sym}")
    ok(not missing_files, "引用的实现文件全部存在", missing_files[:5])
    ok(not missing_syms, "引用的符号在对应文件中真实存在", missing_syms[:5])

    # ---- 3. 引用的测试文件存在 ----
    trefs = re.findall(r"`(tests/[A-Za-z0-9_.-]+\.(?:py|js|sh))`", text)
    ok(len(trefs) >= 6, "至少引用 6 个测试文件", len(trefs))
    missing_t = [t for t in trefs if not os.path.isfile(os.path.join(REPO, t))]
    ok(not missing_t, "引用的测试文件全部存在", missing_t[:5])

    # ---- 4. 禁止伪条款：提到 DIN 743-<n> 的行必须标 ✅已核 / 📝待核 ----
    bad_lines = []
    for i, ln in enumerate(lines, 1):
        if re.search(r"DIN\s*743-\d", ln):
            if ("已核" not in ln) and ("待核" not in ln) and ("待原文核对" not in ln):
                bad_lines.append((i, ln[:80]))
    ok(not bad_lines, "每条 DIN 743-<n> 引用都带 ✅已核 / 📝待核 标记（不凭经验填条款）",
       bad_lines[:3])

    # ---- 5. 边界声明 + 待核数量 ----
    ok(("不能替代签核" in text) and ("待原文核对" in text),
       "文档写明边界：不能替代签核、条款待原文核对")
    n_pending = sum(1 for ln in lines if "待核" in ln or "待原文核对" in ln)
    ok(n_pending >= 10, "至少 10 行标为待核（没有假装全部已核对）", n_pending)
    ok("U 槽" in text or "U形" in text or "U 形" in text,
       "明示 U 槽 / V 缺口无金标覆盖的边界")
    ok("外伸" in text, "明示外伸载荷支反力的处理口径")

    # ---- 6. 关键计算域覆盖 ----
    for kw in ("尺寸效应", "缺口", "σ_mv", "安全系数", "DIN 743-4", "DIN 509", "挠度", "支反力"):
        ok(kw in text, f"映射表覆盖关键域「{kw}」")

    # ---- 7. 门索引里的门号与 run_all.sh 一致 ----
    run_all = open(os.path.join(HERE, "run_all.sh"), encoding="utf-8").read()
    for gate in (7, 24, 25, 27, 28, 30, 31, 40, 41, 42):
        ok(re.search(rf'^hdr "{gate}[ /]', run_all, re.M) is not None,
           f"run_all.sh 存在门 {gate} 的 hdr 条目")

    print(f"\n[DIN743 公式溯源] 检查 {checks} 条 · 失败 {fail} 条")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
