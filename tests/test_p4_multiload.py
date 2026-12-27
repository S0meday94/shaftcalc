# tests/test_p4_multiload.py
"""P4a 护栏：多载荷力学（弯矩逐载荷叠加 + 轴向力逐段叠加）

背景（实测，2026-10-01）：P2 之后 `bending_calculator` 的**支反力**已经遍历载荷列表，
但弯矩公式 `M = Fr_xy_DE · (o_gear − o_DE)` 里的 `Fr_xy_DE` 是**全部齿轮的聚合反力**、
却只乘**一个**齿轮的力臂 —— 于是双齿轮时第二个齿轮处**没有拐点**（曲线被网格插值成直线），
该位置的应力/安全系数必然是错的。

断言：
  ① 分量线性：多齿轮曲线 == 各单齿轮曲线之和（同一 x 网格、排除零宽跳变双点；相对 < 1e-5）
     —— 注意必须按 **Mxy / Mxz 分量**比，`FrM = hypot(Mxy, Mxz)` **不可加**，
        拿 FrM 比会得到假差异（本次实测：恰好差一个轴向力偶 357.36 N·m）。
  ② 每个齿轮处都有**同 x 双点**，左右值逐位 == `*_gear{i}_force1 / 2` 标量。
  ③ 轴向力逐段叠加：N 个齿轮 → N+1 段；首段 == Fa_DE、末段 == Fa_NDE、
     中间段 == Fa_DE − sgn(Fa_DE)·Σ|F_i|（用户拍板口径 D1）。
  ④ 单齿轮不回归：单齿轮时曲线只有 3 个双点位置（DE 中心/齿轮/NDE 中心）、轴向力 2 段
     —— 配合门 5（桌面逐位）与门 7（金标 17826 条）构成"单齿轮零影响"的完整证据链。
"""
import contextlib
import io
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
for p in (REPO, os.path.join(REPO, "backend"), HERE):
    sys.path.insert(0, p)

import numpy as np  # noqa: E402

from scenarios import request_body_from_snapshot  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402
from app.schemas import CalculateRequest  # noqa: E402
from app.service import build_params  # noqa: E402
from services.pipeline import CalculatorChain, run_core  # noqa: E402

SNAP = os.path.join(HERE, "snap", "S1_single_gear_parallel_key__golden.json")
REL_TOL = 1e-5

fail = 0
checks = 0


def ok(cond, msg, extra=None):
    global fail, checks
    checks += 1
    if not cond:
        fail += 1
        print(f"  ❌ {msg}" + ("" if extra is None else f"  → {extra}"))


def body_with(positions, base):
    b = json.loads(json.dumps(base))
    gears = []
    for i, pos in enumerate(positions):
        g = dict(b["gears"][0])
        g["name"] = f"齿轮{i + 1}"
        g["position"] = pos
        gears.append(g)
    b["gears"] = gears
    return b


def curve(payload, key):
    bn = payload["diagrams"]["bending"]
    return (np.asarray([float(v) for v in bn["x"]]),
            np.asarray([float(v) for v in bn[key]]))


def dup_positions(xs):
    seen, dup = set(), set()
    for v in xs:
        r = round(float(v), 9)
        if r in seen:
            dup.add(r)
        seen.add(r)
    return dup


def main():
    client = TestClient(app)
    base, _ = request_body_from_snapshot(SNAP)

    def run(positions):
        with contextlib.redirect_stdout(io.StringIO()):
            r = client.post("/api/calculate", json=body_with(positions, base))
        assert r.status_code == 200, r.text[:200]
        return r.json()

    # ---------- ① 分量线性 ----------
    for label, positions in (("双齿轮@242+260", [242.0, 260.0]),
                             ("双齿轮@200+290", [200.0, 290.0]),
                             ("三齿轮@200+250+290", [200.0, 250.0, 290.0])):
        C = run(positions)
        singles = [run([p]) for p in positions]
        xC = curve(C, "y_Mxy_Fr_dense")[0]
        dup = dup_positions(xC)
        for s in singles:
            dup |= dup_positions(curve(s, "y_Mxy_Fr_dense")[0])
        mask = np.array([round(float(v), 9) not in dup for v in xC])
        for key in ("y_Mxy_Fr_dense", "y_Mxz_Fr_dense"):
            yC = curve(C, key)[1]
            acc = np.zeros_like(yC)
            for s in singles:
                xs, ys = curve(s, key)
                acc += np.interp(xC, xs, ys)
            d = np.abs(yC - acc)[mask]
            ref = max(1.0, float(np.abs(yC).max()))
            ok(d.max() / ref < REL_TOL,
               f"{label} {key} 线性叠加（相对 < {REL_TOL:g}）",
               f"最大差 {d.max():.3e} N·m / 峰值 {np.abs(yC).max():.3f} = {d.max() / ref:.2e}")

    # ---------- ② 每个齿轮都是同 x 双点，且逐位等于标量 ----------
    C = run([242.0, 260.0])
    res = C["results"]
    xC = curve(C, "y_Mxy_Fr_dense")[0]
    for idx, gpos in ((1, 242.0), (2, 260.0)):
        sfx = "gear_force" if idx == 1 else f"gear{idx}_force"
        hit = [i for i, v in enumerate(xC) if abs(v - gpos) < 1e-12]
        ok(len(hit) == 2, f"齿轮{idx}(x={gpos}) 曲线为同 x 双点", f"命中 {len(hit)} 点")
        if len(hit) != 2:
            continue
        for key, lk, rk in (("y_Mxy_Fr_dense", f"Mxy_{sfx}1", f"Mxy_{sfx}2"),
                            ("y_Mxz_Fr_dense", f"Mxz_{sfx}1", f"Mxz_{sfx}2"),
                            ("y_M_Fr_dense", f"FrM_{sfx}1", f"FrM_{sfx}2")):
            y = curve(C, key)[1]
            for side, i, k in (("左", hit[0], lk), ("右", hit[1], rk)):
                want = float(res[k])
                got = float(y[i])
                ok(abs(got - want) <= 1e-9 * max(1.0, abs(want)),
                   f"齿轮{idx}(x={gpos}) {key} {side}极限 == {k}", f"{got!r} vs {want!r}")

    # ---------- ③ 轴向力逐段叠加 ----------
    for label, positions in (("双齿轮@242+260", [242.0, 260.0]),
                             ("双齿轮@200+300", [200.0, 300.0]),
                             ("三齿轮@200+250+290", [200.0, 250.0, 290.0])):
        params = build_params(CalculateRequest(**body_with(positions, base)))
        with contextlib.redirect_stdout(io.StringIO()):
            params, chain = run_core(params, chain=CalculatorChain())
        segs = chain.force_calculator.tension_and_compression_forces(params)
        n = len(positions)
        ok(len(segs) == n + 1, f"{label} 轴向力段数 = 齿轮数+1", f"{len(segs)} 段（期望 {n + 1}）")
        if len(segs) != n + 1:
            continue
        fa_de = float(params["Fa_DE_bearing"])
        fa_nde = float(params["Fa_NDE_bearing"])
        sgn = 1.0 if fa_de >= 0 else -1.0
        ok(segs[0]["force"] == fa_de, f"{label} 首段 == Fa_DE", segs[0]["force"])
        ok(segs[-1]["force"] == fa_nde, f"{label} 末段 == Fa_NDE", segs[-1]["force"])
        acc = 0.0
        for i in range(1, len(segs) - 1):
            acc += abs(float((params.get("gears") or [])[i - 1].force_axial))
            ok(segs[i]["force"] == fa_de - sgn * acc,
               f"{label} 第 {i + 1} 段 == Fa_DE − sgn·Σ|F|", f"{segs[i]['force']} vs {fa_de - sgn * acc}")
        # 每段起点处应有该齿轮的轴向力跳变
        for i in range(1, len(segs)):
            ok(segs[i]["start"] == segs[i - 1]["end"],
               f"{label} 第 {i + 1} 段与前段相接（齿轮处切分）")

    # ---------- ④ 单齿轮不回归 ----------
    A = run([242.0])
    xA = curve(A, "y_Mxy_Fr_dense")[0]
    ok(len(dup_positions(xA)) == 3, "单齿轮曲线仍只有 3 个双点位置（DE中心/齿轮/NDE中心）",
       sorted(dup_positions(xA)))
    ok("gear2_force1" not in A["results"], "单齿轮不产生 gear2 系列标量键")
    params = build_params(CalculateRequest(**body_with([242.0], base)))
    with contextlib.redirect_stdout(io.StringIO()):
        params, chain = run_core(params, chain=CalculatorChain())
    ok("gear_per_load" not in params, "单齿轮不产生 params['gear_per_load']（桌面/金标零影响）")
    ok(len(chain.force_calculator.tension_and_compression_forces(params)) == 2,
       "单齿轮轴向力仍为 2 段")

    print(f"\n[P4a 多载荷力学] 检查 {checks} 条 · 失败 {fail} 条")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
