# tests/test_torque_definition_consistency.py
"""不变量：`torque_at_position` 的实现必须等于**分段定义**。

这条测试正是能提前抓住 2026-10-01 那个 bug 的测试：
  `force_calculator.torque_diagram` 产出两样东西 ——
    ① `segments`：分段定义（每段的 type/start/end，ramp 段带 from/to，constant 带 value）。
       调试打印与行内注释都按它描述，**它就是项目对扭矩数值的定义**；
    ② `torque_func`：独立写的一份插值实现。
  两者曾在一个分支上相反（键在齿轮左侧时齿轮带的 ramp 方向），导致扭剪应力在齿轮带内
  取错值 → 疲劳安全系数错（旧实现在 x=180 处高估安全性）。

判据：把 ① 当基准求值，与 ② 在 [0, total_length] 上密集比对（含全部分段端点），
最大偏差必须小于 1e-9 N·m。以后任何人改 ② 而与 ① 不一致，本测试立即失败。
"""
import contextlib
import io
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "backend"))

from scenarios import SCENARIOS, request_body_from_snapshot  # noqa: E402
from app.service import build_params  # noqa: E402
from app.schemas import CalculateRequest  # noqa: E402
from services.pipeline import CalculatorChain, run_core  # noqa: E402

TOL = 1e-9


def torque_from_definition(pos, segments):
    """按分段**定义**求值（逐段判定，首个命中生效，与实现的遍历顺序一致）。"""
    for s in segments:
        a, b = s["start"], s["end"]
        if a <= pos <= b:
            t = s["type"]
            if t == "zero":
                return 0.0
            if t == "constant":
                return float(s["value"])
            if t in ("ramp_up", "ramp_down"):
                return float(s["from"]) + (float(s["to"]) - float(s["from"])) * (pos - a) / (b - a)
    return 0.0


def main():
    fails = []
    for scen in SCENARIOS:
        body, _ = request_body_from_snapshot(os.path.join(HERE, "snap", f"{scen}__before.json"))
        params = build_params(CalculateRequest(**body))
        chain = CalculatorChain()
        with contextlib.redirect_stdout(io.StringIO()):
            params, chain = run_core(params, chain=chain)

        tf = params.get("torque_func")
        segments = params.get("segments") or []
        L = float(params["total_length"])
        print(f"\n▶ {scen}  分段 {len(segments)} 段  总长 {L}")

        # 采样：均匀 20001 点 ∪ 全部分段端点（含 ±1e-9 邻域，检验跳变两侧）
        xs = set(np.linspace(0.0, L, 20001).tolist())
        for s in segments:
            for key in ("start", "end"):
                v = s[key]
                if isinstance(v, (int, float)) and np.isfinite(v) and 0.0 <= v <= L:
                    xs.update([float(v), max(0.0, v - 1e-9), min(L, v + 1e-9)])
        xs = np.array(sorted(xs))

        got = np.array([tf(x) for x in xs])
        want = np.array([torque_from_definition(x, segments) for x in xs])
        err = np.abs(got - want)
        mx = float(err.max())
        worst = float(xs[int(err.argmax())])
        ok = mx < TOL
        print(f"  实现 vs 定义：max|偏差| = {mx:.3e} N·m @ x={worst:.3f} "
              f"（{len(xs)} 个采样点） {'✅' if ok else '❌'}")
        if not ok:
            bad = xs[err >= TOL]
            print(f"     不一致区间 [{bad.min():.2f}, {bad.max():.2f}] mm，"
                  f"{len(bad)} 点；示例 x={worst:.2f}: 定义={torque_from_definition(worst, segments):.6f} "
                  f"实现={tf(worst):.6f}")
            fails.append(f"{scen}: {mx:.3e} @ {worst:.2f}")

    print()
    if fails:
        print(f"❌ 失败 {len(fails)} 项：{fails}")
        return 1
    print("🎉 扭矩实现与分段定义逐点一致（4 工况，含全部分段端点与跳变两侧）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
