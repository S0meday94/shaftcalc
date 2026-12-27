# tests/test_bending_jump_declarations.py
"""弯矩曲线零宽跳变：**声明 ←→ 曲线** 一致性护栏

背景（2026-10-01 修的那类 bug）：弯矩在齿轮合力点、轴承中心、外部弯矩点处存在
**零宽跳变**（fr_table 用 `(x, x ± 1e-4)` 一对点表达）。跳变宽度 1e-4 mm 比密集网格
0.04 mm 小 400 倍、比传输网格 0.67 mm 小 6700 倍 —— `np.interp` 只会取到"斜坡"上的
中间值，网页画出来是被抹平的斜坡，与轴图、疲劳校核用的标量对不上（实测齿轮点
486.77 vs 真值 536.174 / 411.456）。

修法是"显式声明 + 从模型标量取值"（services/diagrams.py::_MOMENT_JUMPS /
_apply_anchor_limits）。既然靠声明，就必须防止**声明与曲线脱节**：

  ① 曲线 == 声明 + 极限：对**每个锚点**，响应曲线必须恰好给出预期点 ——
     锚点整体是跳变点（任一系列左右值不等）→ 同 x 双点，值 = 声明的模型标量
     （无声明则取左右极限）；否则单点，值 = 节点真值。少了会退回"抹平斜坡"，
     多了会出现莫名其妙的重复点。
  ② 曲线 → 声明：凡密集曲线上**肉眼可见**的跳变（相对差 > 1e-5）都必须在
     `services/diagrams.py::_moment_jumps()` 里登记 —— 否则说明 calculators 里新增了跳变点而 Web 曲线
     又会被静默抹平（同一类 bug 复发）。
"""
import contextlib
import io
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
for p in (REPO, os.path.join(REPO, "backend"), HERE):
    sys.path.insert(0, p)

import numpy as np  # noqa: E402

from scenarios import SCENARIOS, request_body_from_snapshot  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402
from app.schemas import CalculateRequest  # noqa: E402
from app.service import build_params  # noqa: E402
from services.pipeline import CalculatorChain, run_core  # noqa: E402
from services.diagrams import (  # noqa: E402
    _BENDING_SERIES, _anchor_points, _declared_jump, _is_jump,
    _limits_at, _moment_jumps,
)
from calculators.bending_moments import compute_bending_curves  # noqa: E402

SNAP = os.path.join(HERE, "snap")
VISIBLE_REL = 1e-5      # "肉眼可见"的跳变阈值（1e-6 级残差是 1e-4 宽度在斜率上的余量）

fail = 0
checks = 0


def ok(cond, msg, extra=None):
    global fail, checks
    checks += 1
    if not cond:
        fail += 1
        print(f"  ❌ {msg}" + ("" if extra is None else f"  → {extra}"))


def rel(a, b):
    return abs(a - b) / max(1.0, abs(a), abs(b))


def main():
    client = TestClient(app)
    n_points_checked = 0
    for scen in SCENARIOS:
        body, _ = request_body_from_snapshot(os.path.join(SNAP, scen + "__golden.json"))
        with contextlib.redirect_stdout(io.StringIO()):
            resp = client.post("/api/calculate", json=body)
        assert resp.status_code == 200, resp.text[:300]
        bn = resp.json()["diagrams"]["bending"]

        # 同一套计算链拿密集曲线 + 完整 params（降采样前的真值来源）
        params = build_params(CalculateRequest(**body))
        with contextlib.redirect_stdout(io.StringIO()):
            params, _chain = run_core(params, chain=CalculatorChain())
            curves = compute_bending_curves(params)
        xs_dense = np.asarray(curves["x_dense"], dtype=float)
        dense = {k: np.asarray(curves[k], dtype=float) for k in _BENDING_SERIES}
        lo, hi = float(xs_dense[0]), float(xs_dense[-1])
        xs = [float(v) for v in bn["x"]]

        for pos, pos_keys in _anchor_points(params):
            lims = {k: _limits_at(xs_dense, dense[k], pos) for k in _BENDING_SERIES}
            exp = {k: (_declared_jump(params, pos_keys, k) or lims[k]) for k in _BENDING_SERIES}

            # ---- ② 曲线 → 声明：可见跳变必须登记 ----
            for k in _BENDING_SERIES:
                if _is_jump(*lims[k]) and rel(*lims[k]) > VISIBLE_REL:
                    ok(_declared_jump(params, pos_keys, k) is not None,
                       f"{scen} 跳变已登记：x={pos:g} {k}"
                       f"（{lims[k][0]:.6f} → {lims[k][1]:.6f}）",
                       f"来源键 {pos_keys}；请在 services/diagrams.py::_MOMENT_JUMPS 登记")

            # ---- ① 曲线 == 声明 + 极限 ----
            in_range = lo <= pos <= hi
            two = in_range and any(_is_jump(*exp[k]) for k in _BENDING_SERIES)
            idx = [i for i, v in enumerate(xs)
                   if abs(v - pos) <= 1e-12 * max(1.0, abs(pos))]
            want = (2 if two else 1) if in_range else 0
            ok(len(idx) == want,
               f"{scen} 锚点 x={pos:g} 曲线点数 = {want}（实得 {len(idx)}）",
               f"跳变锚点={two}，在轴内={in_range}")
            if not idx:
                continue
            n_points_checked += 1
            for k in _BENDING_SERIES:
                lv, rv = exp[k]
                got = float(bn[k][idx[0]])
                ok(abs(got - lv) <= 1e-9 * max(1.0, abs(lv)),
                   f"{scen} x={pos:g} {k} 左值 = {lv!r}", f"实得 {got!r}")
                if want == 2:
                    got2 = float(bn[k][idx[1]])
                    ok(abs(got2 - rv) <= 1e-9 * max(1.0, abs(rv)),
                       f"{scen} x={pos:g} {k} 右值 = {rv!r}", f"实得 {got2!r}")

    print(f"\n[弯矩跳变声明] 工况 {len(SCENARIOS)} 个 · 检查 {checks} 条 · 失败 {fail} 条"
          f" · 覆盖锚点 {n_points_checked} 个")
    print(f"  声明表：{len(_moment_jumps(params))} 个位置（含每个齿轮）")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
