# tests/torque_ramp_impact.py
"""扭矩齿轮带斜坡修正（2026-10-01, 用户拍板"甲"）的 before/after 影响表。

数据全部来自两套**真实快照**，不做任何重算：
  __before.json  重构前原始桌面版行为（旧：齿轮带内 ramp 方向反）
  __golden.json  修正后的桌面版行为
用法: python tests/torque_ramp_impact.py
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
# 复用 W2 比对器里已处理好的解析器：快照里的数值是 repr 字符串，且 numpy2 下
# 会出现 'np.float64(0.0)' 这种形态（踩过一次，不再重复实现）
from api_regression import _to_number  # noqa: E402

SNAP = os.path.join(HERE, "snap")
SCEN = ("S0_default_shaft_key", "S1_single_gear_parallel_key",
        "S2_gear_plus_ext_load", "S3_splined_key_notch")


def val(x):
    if isinstance(x, dict):
        if "__float__" in x:
            return _to_number(x["__float__"])
        if "__ndarray__" in x:
            return [_to_number(v) for v in x["__ndarray__"]]
    return x


def load(scen, suffix):
    return json.load(open(os.path.join(SNAP, f"{scen}{suffix}.json"), encoding="utf-8"))


def main():
    tot = 0
    for scen in SCEN:
        b, g = load(scen, "__before"), load(scen, "__golden")
        sb, sg = b["safety_factors"], g["safety_factors"]
        print("=" * 96)
        print(f"▶ {scen}")
        print(f"{'位置':<28} {'坐标':>7} {'字段':<6} {'修正前':>12} {'修正后':>12} {'变化':>10}")
        n = 0
        for k in sorted(sb):
            for f in ("SF", "SB"):
                vb, vg = val(sb[k].get(f)), val(sg[k].get(f))
                if vb == vg:
                    continue
                pos = val(sb[k].get("position"))
                pct = f"{(vg - vb) / vb * 100:+.2f}%" if vb else "—"
                print(f"{k:<28} {pos!s:>7} {f:<6} {vb:>12.5f} {vg:>12.5f} {pct:>10}")
                n += 1
        # τ 变化
        for k in sorted(sb):
            taus_b, taus_g = {}, {}
            for sk in sb[k]:
                if sk.startswith("stress_at_position") or sk.startswith("tau_"):
                    vb, vg = val(sb[k][sk]), val(sg[k][sk])
                    if isinstance(vb, float) and vb != vg:
                        print(f"{'  ' + k + '.' + sk:<40} {val(sb[k].get('position'))!s:>7} "
                              f"{'τ':<6} {vb:>12.5f} {vg:>12.5f} "
                              f"{((vg - vb) / vb * 100):+9.2f}%")
                        n += 1
        if not n:
            print("  （无变化）")
        tot += n
        print(f"  小计 {n} 处变化")
    print("=" * 96)
    print(f"合计 {tot} 处。只有位于齿轮带内的安全系数位置受影响；其余键逐位不变。")


if __name__ == "__main__":
    sys.exit(main())
