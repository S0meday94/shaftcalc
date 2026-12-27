# tests/test_w4_curves.py
"""W4 曲线不变量（独立于金标的一层检查）

为什么要有这一层：api_regression 的 ⑤ 只证明「API 曲线 == 桌面金标曲线」（逐位），
它能抓序列化/契约问题，但**抓不到"两边都错成同一个样子"**。这里用与金标无关的
物理/自洽约束再兜一层 —— 特别是挠度"静默全 0"（W3 真发生过：函数级 Qt import
被 except 吞掉，挠度整条曲线全 0，逐位回归反而会因为两边都改了就放过）。

断言（全部与金标无关）：
  ① 挠度非零：峰值 > 1e-6 μm（抓"静默全 0"）
  ② 挠度在两端支撑附近 ≈ 0（相对峰值 < 1%）；支撑位置取自已金标验证的 o_*_bearing_force
  ③ 挠度自洽：|hypot(xy, xz) − total| / total < 1e-12（三条曲线必须同源）
  ④ x 网格单调不减、首 0、末 = total_length
  ⑤ 扭矩跳变点全部落在 x 采样上（否则跳变会被画成斜线）
  ⑥ 标记点 x 等于其 source 字段指向的 results 标量（标称与曲线同源）
  ⑦ diagrams.torque.max == results.torque_value
  ⑧ 弯矩曲线峰值 == max(|FrM_*| 标量)（**逐位**，2026-10-01 起）
  ⑨ 曲线里不得出现 nan
  ⑩ 零宽跳变（齿轮合力点 / NDE 轴承中心）必须是"左右极限双点"，且逐位等于标量
  ⑪ Mxy / Mxz 分量在齿轮点的左右极限也逐位等于各自标量

⑧/⑩/⑪ 的由来（2026-10-01）：弯矩在齿轮合力点、轴承中心处存在**零宽跳变**
（fr_table 用 `(x, x+1e-4)` 一对点表达），而密集网格 0.04 mm、传输网格 0.67 mm
都比它粗几百倍 —— 于是 `np.interp` 取到的是"斜坡"上的中间值（实测 S1 齿轮点
486.77，真值 536.174 / 411.456，差 9.21%），网页画出来是被抹平的斜坡，
与轴图、疲劳校核用的标量对不上。修法见 services/diagrams.py::_apply_anchor_limits。

另打印**信息型**对比：曲线在齿轮合力点的左/右极限 vs 标量 FrM_gear_force1/2，
以及曲线峰值 vs 标量峰值（修复后三者应逐位一致）。
"""
import contextlib
import io
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "backend"))

from scenarios import SCENARIOS, request_body_from_snapshot  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402

SNAP = os.path.join(HERE, "snap")
FRM_KEYS = ("FrM_gear_force1", "FrM_gear_force2", "FrM_DE_bearing_force", "FrM_NDE_bearing_force",
            "FrM_DE_bearing_mid", "FrM_NDE_bearing_mid")

fail = 0
checks = 0


def ok(cond, msg, extra=None):
    global fail, checks
    checks += 1
    if not cond:
        fail += 1
        print(f"  ❌ {msg}" + ("" if extra is None else f"  → {extra}"))


def num(v):
    if isinstance(v, str):
        if v == "inf":
            return float("inf")
        if v == "-inf":
            return float("-inf")
        if v == "nan":
            return float("nan")
        return float(v)
    return v


def near(a, b, tol, msg):
    ok(abs(a - b) <= tol, msg, f"{a!r} vs {b!r} (Δ={abs(a - b):.3e})")


def resolve(results, path):
    """把 markers.source 这样的路径解析到 results 里的值（支持 'gear_info.start' 这种点号路径）。
    解析不到或解析出非数值（如 'valid_keys' 指向列表）时返回 None。"""
    if not isinstance(path, str):
        return None
    cur = results
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur if isinstance(cur, (int, float)) else None


def check(scen, payload):
    r = payload["results"]
    d = payload["diagrams"]
    L = num(r["total_length"])
    bn, tq, df = d.get("bending"), d.get("torque"), d.get("deflection")
    for name, c in (("bending", bn), ("torque", tq), ("deflection", df)):
        ok(bool(c and c.get("x")), f"{scen} 有 {name} 曲线")

    # ④ x 网格
    for name, c in (("bending", bn), ("torque", tq), ("deflection", df)):
        x = c["x"]
        ok(x[0] == 0.0, f"{scen}/{name} x 起点 0", x[0])
        near(x[-1], L, 1e-9 * L, f"{scen}/{name} x 终点 = total_length")
        ok(all(x[i] <= x[i + 1] for i in range(len(x) - 1)), f"{scen}/{name} x 单调不减")

    # ① / ② / ③ 挠度
    peak = max(abs(num(v)) for v in df["total_um"])
    ok(peak > 1e-6, f"{scen} 挠度非零（抓静默全 0）", f"峰值 {peak:.3e} μm")
    for key in ("xy_um", "xz_um", "total_um"):
        ok(all(math.isfinite(num(v)) for v in df[key]), f"{scen} 挠度 {key} 无非有限值")
    worst = 0.0
    for a, b, c in zip(df["xy_um"], df["xz_um"], df["total_um"]):
        a, b, c = num(a), num(b), num(c)
        if c:
            worst = max(worst, abs(math.hypot(a, b) - c) / abs(c))
    ok(worst < 1e-12, f"{scen} 挠度自洽 hypot(xy,xz)==total", f"最大相对误差 {worst:.3e}")
    for side, pk in (("DE", "o_DE_bearing_force"), ("NDE", "o_NDE_bearing_force")):
        pos = num(r[pk])
        i = min(range(len(df["x"])), key=lambda k: abs(df["x"][k] - pos))
        ratio = abs(num(df["total_um"][i])) / peak
        ok(ratio < 0.01, f"{scen} {side} 支撑附近挠度 ≈ 0", f"{ratio * 100:.4f}% 峰值")

    # ⑤ 扭矩跳变点必须落在采样上
    knots = [num(v) for v in tq["knots"]]
    xs = [num(v) for v in tq["x"]]
    miss = [k for k in knots if not any(abs(k - t) < 1e-9 for t in xs)]
    ok(not miss, f"{scen} 全部跳变点都在扭矩采样上", f"缺 {miss}")
    ok(0.0 in knots and L in knots, f"{scen} 跳变点含 0 与 L", str(knots))
    # 竖直段：同一 x 出现两次
    dup = sum(1 for i in range(1, len(xs)) if xs[i] == xs[i - 1])
    ok(dup >= len([k for k in knots if 0 < k < L]),
       f"{scen} 每个内部跳变点都有竖直双点", f"重复 x 次数 {dup}")

    # ⑥ 标记点 x == 其 source 指向的 results 标量
    for name, c in (("bending", bn), ("deflection", df), ("torque", tq)):
        mk = c.get("markers") or []
        ok(len(mk) > 0, f"{scen}/{name} 有特征位置标记")
        for m in mk:
            src = m.get("source")
            # source 可以是顶层键（o_gear_force）或点号路径（gear_info.start）
            ok(src in r or resolve(r, src) is not None,
               f"{scen}/{name} 标记 {m.get('label')} 的 source 可解析", str(src))
            ref = resolve(r, src)
            if ref is not None:
                near(num(m["x"]), num(ref), 1e-9 * max(1.0, abs(num(ref))),
                     f"{scen}/{name} 标记 {m.get('label')} x == results.{src}")
            else:
                ok(True, "")     # source 指向列表/结构（如 valid_keys）→ 只校验范围
            ok(0.0 <= num(m["x"]) <= L, f"{scen}/{name} 标记 {m.get('label')} x 在轴长内")

    # ⑦ 扭矩曲线自带 max == torque_value
    near(num(tq["max"]), num(r["torque_value"]), 1e-9 * abs(num(r["torque_value"])),
         f"{scen} torque.max == results.torque_value")

    # ⑧ 弯矩曲线峰值 == 标量峰值（逐位）
    # 源曲线分段线性，极值必在节点上，而所有节点的值都在 FrM_* 标量里（含 0 值节点），
    # 所以这里可以要到逐位相等 —— 2026-10-01 起锚点走精确极限后才成立。
    # 以前只能放 0.97（实测丢峰 1.008%：齿轮合力点的左极限被插值抹成斜坡上的值）。
    scalars = [abs(num(r[k])) for k in FRM_KEYS if k in r and math.isfinite(num(r[k]))]
    ref = max(scalars)
    bpeak = max(abs(num(v)) for v in bn["y_M_Fr_dense"])
    near(bpeak, ref, 1e-9 * ref, f"{scen} 弯矩曲线峰值 == 标量峰值（逐位）")

    # ⑩ 零宽跳变必须是"左右极限双点"，且逐位等于标量（否则网页画的是被抹平的斜坡）
    #    lkey/rkey = None 表示该侧按模型应为 0（fr_table 的 ±1e-4 辅助点）。
    for pos_key, lkey, rkey in (("o_gear_force", "FrM_gear_force1", "FrM_gear_force2"),
                                ("o_DE_bearing_mid", None, "FrM_DE_bearing_mid"),
                                ("o_NDE_bearing_mid", "FrM_NDE_bearing_mid", None)):
        p = num(r[pos_key])
        xs_b = [num(v) for v in bn["x"]]
        ys_b = [num(v) for v in bn["y_M_Fr_dense"]]
        idx = [i for i, v in enumerate(xs_b) if abs(v - p) <= 1e-12 * max(1.0, abs(p))]
        ok(len(idx) == 2, f"{scen} 弯矩曲线含锚点 x={p} 恰好两次（同 x 双点）",
           f"命中 {len(idx)} 次")
        if len(idx) != 2:
            continue
        i = idx[0]
        lv = 0.0 if lkey is None else num(r[lkey])
        rv = 0.0 if rkey is None else num(r[rkey])
        near(ys_b[i], lv, 1e-9 * max(1.0, abs(lv)),
             f"{scen} 曲线@x={p} 左极限 == {lkey or '0'}")
        near(xs_b[i + 1], p, 1e-12 * max(1.0, abs(p)),
             f"{scen} 跳变双点同 x（可竖直跳变）")
        near(ys_b[i + 1], rv, 1e-9 * max(1.0, abs(rv)),
             f"{scen} 曲线@x={p} 右极限 == {rkey or '0'}")
        ok(0.0 <= ys_b[i] <= ref * 1.0000001 and 0.0 <= ys_b[i + 1] <= ref * 1.0000001,
           f"{scen} 跳变双点在 [0, 标量峰值] 内", f"{ys_b[i]:.4f} / {ys_b[i + 1]:.4f}")

    # ⑪ 曲线与轴图/标量同源：Mxy/Mxz 分量在齿轮点的左右极限也必须等于各自标量
    for key_l, key_r in (("Mxy_gear_force1", "Mxy_gear_force2"),
                         ("Mxz_gear_force1", "Mxz_gear_force2")):
        series = "y_Mxy_Fr_dense" if key_l.startswith("Mxy") else "y_Mxz_Fr_dense"
        xs_b = [num(v) for v in bn["x"]]
        ys_b = [num(v) for v in bn[series]]
        i = [j for j, v in enumerate(xs_b) if abs(v - num(r["o_gear_force"])) <= 1e-12][0]
        near(ys_b[i], num(r[key_l]), 1e-9 * max(1.0, abs(num(r[key_l]))),
             f"{scen} {series}@齿轮 左极限 == {key_l}")
        near(ys_b[i + 1], num(r[key_r]), 1e-9 * max(1.0, abs(num(r[key_r]))),
             f"{scen} {series}@齿轮 右极限 == {key_r}")

    # ⑨ 无 nan
    for name, key in (("bending", "y_M_Fr_dense"), ("torque", "y"), ("deflection", "total_um")):
        c = {"bending": bn, "torque": tq, "deflection": df}[name]
        bad = [i for i, v in enumerate(c[key]) if isinstance(num(v), float) and math.isnan(num(v))]
        ok(not bad, f"{scen}/{name} 无 nan", f"位置 {bad[:5]}")

    # 信息型：曲线在齿轮合力点 vs 标量（2026-10-01 起应为逐位一致，正常打印 0.00%）
    gx, gs = num(r["o_gear_force"]), num(r["FrM_gear_force1"])
    xs2 = [num(v) for v in bn["x"]]
    ys = [num(v) for v in bn["y_M_Fr_dense"]]
    i = [j for j, v in enumerate(xs2) if abs(v - gx) <= 1e-12][0]
    cy = ys[i]
    return (f"{scen}: 曲线@齿轮(左极限) {cy:.6f} vs 标量 {gs:.6f}"
            f"（差 {abs(cy - gs) / abs(gs) * 100:.4f}%）"
            f" · 右极限 {ys[i + 1]:.6f} vs {num(r['FrM_gear_force2']):.6f}"
            f" · 曲线峰值 {bpeak:.6f} vs 标量峰值 {ref:.6f}")


def main():
    client = TestClient(app)
    infos = []
    for scen in SCENARIOS:
        snap = os.path.join(SNAP, scen + "__before.json")
        body, _ = request_body_from_snapshot(snap)
        with contextlib.redirect_stdout(io.StringIO()):
            resp = client.post("/api/calculate", json=body)
        assert resp.status_code == 200, resp.text[:300]
        payload = resp.json()
        assert payload.get("ok"), str(payload)[:300]
        infos.append(check(scen, payload))

    print(f"[W4 曲线不变量] 工况 {len(SCENARIOS)} 个 · 检查 {checks} 条 · 失败 {fail} 条")
    print("  信息型对比（不作断言，仅供人工判断）：")
    for i in infos:
        print("   ", i)
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
