# tests/audit_golden_diff.py
"""__golden 金标重生成前后的**差异范围审计**（把"我们知道该动哪些键"变成断言）。

__golden 是「当前代码行为」这一侧的唯一锚：api_regression / api_smoke /
test_w5_concurrency / test_w2_selfcheck 都拿它比对。直接覆盖而没人核对，
等于把回归护栏悄悄拆掉 —— 所以重生成时必须**事先声明应该动哪些键**，
本脚本负责断言除这些键之外一个都没变。

用法:
    python tests/audit_golden_diff.py --old a.json --new b.json \
        --allow diagrams.bending [--allow 更多前缀] [--max-depth 3]

退出码: 0 = 差异全在允许前缀内；1 = 有越界差异或无差异但声明了 allow（提示声明过期）。
"""
import argparse
import json
import sys


def walk(path, a, b, out, depth, max_depth):
    if type(a) is not type(b):
        out.add(path)
        return
    if isinstance(a, dict):
        for k in sorted(set(a) | set(b)):
            if k not in a or k not in b:
                out.add(f"{path}.{k}" if path else k)
                continue
            if depth >= max_depth:
                if a[k] != b[k]:
                    out.add(f"{path}.{k}" if path else k)
                continue
            walk(f"{path}.{k}" if path else k, a[k], b[k], out, depth + 1, max_depth)
    elif isinstance(a, list):
        if a != b:
            out.add(path or "<root>")
    else:
        # ⚠️ 2026-10-01 修：原先这里**没有 else 分支**，于是任何深度 < max_depth 的
        # 标量变化都被静默吞掉 —— 实测顶层 `total_length`、`params.undercut_standard`
        # 改了却报"差异 0 处"。标量必须在**任何**深度都比，max_depth 只用来控制
        # "深入到哪一层就整块比"（输出粒度），不能当作"浅层不比"的借口。
        if a != b:
            out.add(path or "<root>")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--old", required=True)
    ap.add_argument("--new", required=True)
    ap.add_argument("--allow", action="append", default=[],
                    help="允许变化的路径前缀（可多次）")
    ap.add_argument("--max-depth", type=int, default=3)
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--allow-unused-ok", action="store_true",
                    help="允许声明的前缀在本工况无差异（多工况批处理用；单工况审计仍会判过期）")
    args = ap.parse_args()

    old = json.load(open(args.old, encoding="utf-8"))
    new = json.load(open(args.new, encoding="utf-8"))
    changed = set()
    walk("", old, new, changed, 0, args.max_depth)

    outside = sorted(p for p in changed
                     if not any(p == a or p.startswith(a + ".") for a in args.allow))
    inside = sorted(p for p in changed if p not in outside)

    if not args.quiet:
        print(f"  差异路径 {len(changed)} 处（深度 ≤ {args.max_depth}）：")
        for p in inside:
            print(f"    ✅ 已声明 {p}")
        for p in outside:
            print(f"    ❌ 越界   {p}")
    if outside:
        print("  ❌ 存在未声明的金标差异 —— 要么是回归漂移，要么是声明漏了")
        return 1
    if not changed and args.allow:
        print("  ⚠️  声明了 allow 但两版金标完全一致 —— 本工况无差异（多工况批处理时属正常）")
        return 0 if args.allow_unused_ok else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
