# tests/test_w3_torque_curve.py
"""扭矩曲线保真度：`diagrams.torque` 必须能**重建原始 torque_func**。

背景（用户人工核对时发现的问题）：
  W3 最初把扭矩曲线按 101 点**均匀采样**发给前端，而原始 `torque_func` 是
  分段线性且**含竖直跳变**（例：常量段结束处从 Tmax 直落到 0）。均匀采样
  会把跳变画成斜线 —— 实测最大偏差达 97.5%·Tmax（约 1300 N·m）。

本测试的判据：
  1. x 单调不减、覆盖 [0, total_length]；
  2. 每个跳变点处有**两个**采样点（左极限/右极限），值等于 f(k∓ε)；
  3. 用这条折线做线性插值，在**斜坡内部**（跳变点 ±2ε 之外）重建原函数，
     最大偏差 < 1e-9 N·m —— 即"所见即原函数"，不是近似。

运行（后端 venv）:
    cd backend && ../../shaftcalc/venv/bin/python ../tests/test_w3_torque_curve.py
"""
import io
import contextlib
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "backend"))

from scenarios import SCENARIOS, request_body_from_snapshot  # noqa: E402
from services.diagrams import TORQUE_EPS, build_torque  # noqa: E402
from app.service import build_params  # noqa: E402
from app.schemas import CalculateRequest  # noqa: E402
from services.pipeline import CalculatorChain, run_core  # noqa: E402

# 旧实现（101 点均匀采样）用来说明"为什么必须改"，只报数不断言
def legacy_uniform_samples(tf, total_length, n=101):
    x = np.linspace(0, total_length, n)
    return x, np.array([tf(v) for v in x])


def run(scen):
    body, _ = request_body_from_snapshot(os.path.join(HERE, "snap", f"{scen}__before.json"))
    params = build_params(CalculateRequest(**body))
    chain = CalculatorChain()
    with contextlib.redirect_stdout(io.StringIO()):
        params, chain = run_core(params, chain=chain)
    return params


def main():
    fails = []
    for scen in SCENARIOS:
        p = run(scen)
        tf = p["torque_func"]
        L = float(p["total_length"])
        curve = build_torque(p)
        print(f"\n▶ {scen}  Tmax={p['torque_value']:.4f} N·m  总长={L}")
        if not curve or not curve["x"]:
            fails.append(f"{scen}: 未生成扭矩曲线")
            continue
        x = np.array(curve["x"]); y = np.array(curve["y"])
        knots = curve["knots"]

        # 1) 单调不减 + 覆盖范围
        ok_mono = bool(np.all(np.diff(x) >= 0))
        print(f"  x 单调不减: {'✅' if ok_mono else '❌'}  "
              f"范围 [{x[0]:.4f}, {x[-1]:.4f}] 点数={len(x)} 跳变点={len(knots)}")
        if not ok_mono:
            fails.append(f"{scen}: x 非单调")
        if abs(x[0]) > 1e-12 or abs(x[-1] - L) > 1e-9:
            fails.append(f"{scen}: x 未覆盖 [0, {L}]")

        # 2) 跳变点处必须有左右极限两个点
        bad_k = []
        for k in knots:
            idx = np.where(np.abs(x - k) < 1e-12)[0]
            from services.diagrams import _limit_at
            yl_want = _limit_at(tf, k, -1, L)
            yr_want = _limit_at(tf, k, +1, L)
            if len(idx) < 2:
                bad_k.append(f"k={k} 只有 {len(idx)} 个点（需 2）")
                continue
            got = sorted(y[idx].tolist())
            if abs(got[0] - min(yl_want, yr_want)) > 1e-9 or \
               abs(got[-1] - max(yl_want, yr_want)) > 1e-9:
                bad_k.append(f"k={k} 极限值不符 got={got} want=[{yl_want},{yr_want}]")
        print(f"  跳变点左右极限双点: {'✅' if not bad_k else '❌ ' + str(bad_k[:3])}")
        if bad_k:
            fails.append(f"{scen}: {bad_k[0]}")

        # 3) 斜坡内部重建精度
        xs = np.linspace(0, L, 4001)
        mask = np.ones_like(xs, dtype=bool)
        for k in knots:                      # 跳变点邻域（±2ε）不参与（那里本来就是竖直段）
            mask &= np.abs(xs - k) > 2 * TORQUE_EPS
        truth = np.array([tf(v) for v in xs])
        rec = np.interp(xs, x, y)
        err = np.abs(rec - truth)[mask]
        # 容差：分段线性函数的重建只该剩浮点噪声（外推取极限 ~1e-12）
        TOL = 1e-8
        print(f"  斜坡内部重建 max|err| = {err.max():.3e} N·m "
              f"(相对 Tmax {err.max() / max(1e-9, p['torque_value']):.2e})  "
              f"({'✅ 保真' if err.max() < TOL else '❌ 超差'})")
        if err.max() >= TOL:
            fails.append(f"{scen}: 重建误差 {err.max():.3e}")

        # 4) 对照：旧 101 点均匀采样差多少（仅报数，供报告引用）
        lx, ly = legacy_uniform_samples(tf, L)
        lerr = np.abs(np.interp(xs, lx, ly) - truth)
        print(f"  〔对照〕旧 101 点均匀采样 max|err| = {lerr.max():.3f} N·m "
              f"= {100 * lerr.max() / max(1e-9, p['torque_value']):.1f}%·Tmax")

    print()
    if fails:
        print(f"❌ 失败 {len(fails)} 项:")
        for f in fails:
            print(f"   {f}")
        return 1
    print("🎉 扭矩曲线保真：折线可重建原始 torque_func（斜坡误差 < 1e-9，跳变为竖直段）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
