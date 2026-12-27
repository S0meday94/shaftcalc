# tests/test_reproducibility.py
"""P1 固定依赖 + 数值比较规则（2026-12-27，门 34）

验收标准（用户评审 P1）：**回归测试可跨环境重复**。
  · 所有 requirements*.txt 只能精确钉版本（==），不许 >= / ~= / 区间；
  · 当前 venv 里装的后端/测试依赖版本必须与钉版本逐一相等（跨环境不一致就当场报红）；
  · 数值比较三档规则（逐位相等 / 恒等式 rel 1e-9 / 外部对拍 pct）函数行为正确 + 文档在；
  · FEM 独立 runner 与说明文档在（不在本门真跑 FEM）。
"""
import importlib.metadata as md
import math
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import numeric_policy as NP  # noqa: E402

fail = 0
checks = 0


def ok(cond, msg, extra=None):
    global fail, checks
    checks += 1
    if not cond:
        fail += 1
        print(f"  ❌ {msg}" + ("" if extra is None else f"  → {extra}"))


_LINE = re.compile(r"^([A-Za-z0-9_.\-]+)(\[[^\]]+\])?==([0-9][^\s;#]*)$")


def parse_req(path):
    """返回 [(dist_name, version)]；遇到任何非 == 约束直接抛 AssertionError。"""
    out, bad = [], []
    with open(path, encoding="utf-8") as f:
        for i, raw in enumerate(f, 1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            m = _LINE.match(line)
            if not m:
                bad.append((i, line))
            else:
                out.append((m.group(1), m.group(3)))
    return out, bad


def main():
    # ---------- 1. 依赖全部精确钉版本 ----------
    req_files = {
        "backend/requirements.txt": "runtime",
        "backend/requirements-dev.txt": "dev",
        "backend/requirements-viz.txt": "viz",
    }
    parsed = {}
    for rel in req_files:
        path = os.path.join(REPO, rel)
        ok(os.path.isfile(path), f"存在 {rel}", path)
        if not os.path.isfile(path):
            continue
        items, bad = parse_req(path)
        parsed[rel] = items
        ok(len(items) > 0, f"{rel} 有依赖条目", len(items))
        ok(not bad, f"{rel} 全部是 == 精确版本（无 >= / ~= / 区间）", bad[:3])
        for name, ver in items:
            ok(bool(ver.strip()), f"{rel}: {name} 版本号非空", ver)

    # ---------- 2. 当前环境版本 == 钉版本（后端 + dev） ----------
    pyver = "%d.%d" % sys.version_info[:2]
    ok(pyver == "3.12", "当前 Python 3.12（基线 3.12.3）", sys.version)
    for rel in ("backend/requirements.txt", "backend/requirements-dev.txt"):
        for name, ver in parsed.get(rel, []):
            dist = name.replace("_", "-")
            try:
                got = md.version(dist)
            except md.PackageNotFoundError:
                ok(False, f"{rel}: 当前环境未安装 {name}（应为 {ver}）")
                continue
            ok(got == ver, f"{rel}: {name} 安装版本 == 钉版本", f"装={got} 钉={ver}")

    # ---------- 3. 数值比较规则三档行为 ----------
    ok(NP.exact(1.0, 1.0) is True, "exact: 相等 → True")
    ok(NP.exact(1.0, math.nextafter(1.0, 2.0)) is False,
       "exact: 1 ULP 差（nextafter）→ False（金标不许容差）")
    ok(NP.exact("inf", "inf") is True, "exact: 'inf' 字符串按字符串相等")

    ok(NP.rel_close(1.0, 1.0 + 1e-12) is True, "rel_close: 1e-12 差 → True（≤1e-9）")
    ok(NP.rel_close(1.0, 1.0 + 1e-6) is False, "rel_close: 1e-6 差 → False")
    ok(NP.rel_close(0.0, 1e-13) is True, "rel_close: atol 兜底 1e-13 → True")
    ok(NP.rel_close(float("inf"), float("inf")) is True, "rel_close: inf==inf → True")
    ok(NP.rel_close(float("nan"), float("nan")) is False, "rel_close: nan → False")

    ok(NP.within_pct(2.555 * 1.029, 2.555, 3.0) is True, "within_pct: +2.9% 在 ±3% 内")
    ok(NP.within_pct(2.555 * 1.031, 2.555, 3.0) is False, "within_pct: +3.1% 超出 ±3%")
    ok(NP.within_pct(0.0, 0.0, 3.0) is True, "within_pct: ref=0 退化为绝对 1e-12")

    # ---------- 4. 规则/环境文档与 FEM runner 在 ----------
    numdoc = os.path.join(REPO, "docs", "数值比较规则.md")
    ok(os.path.isfile(numdoc), "docs/数值比较规则.md 在")
    if os.path.isfile(numdoc):
        t = open(numdoc, encoding="utf-8").read()
        ok("逐位" in t and "==" in t and "1e-9" in t, "数值规则文档含 逐位/==/1e-9 三档")
    femdoc = os.path.join(REPO, "docs", "FEM环境与验证算例.md")
    ok(os.path.isfile(femdoc), "docs/FEM环境与验证算例.md 在")
    if os.path.isfile(femdoc):
        t = open(femdoc, encoding="utf-8").read()
        ok("223.88" in t and "2.555" in t and "calculix-ccx" in t,
           "FEM 文档含金标锚点（223.88 / 2.555）与求解器安装方式")
    runner = os.path.join(HERE, "run_fem.sh")
    ok(os.path.isfile(runner), "tests/run_fem.sh 在")
    if os.path.isfile(runner):
        t = open(runner, encoding="utf-8").read()
        ok("--check" in t and "test_fem_shaft.py" in t and "test_fem_local.py" in t,
           "run_fem.sh 有环境自检 + 两个 FEM 测试文件")

    print(f"\n[依赖固定/数值比较] 检查 {checks} 条 · 失败 {fail} 条")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
