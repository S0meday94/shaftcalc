# tests/test_p4c_torque.py
"""P4c：多段扭矩模型（建议②）与"连接不许碰力学"的**严格版**护栏

背景：旧实现把每个输入键的分段直接 extend 拼接，物理上等于"每个键各自把全部
扭矩传给同一个齿轮"——建议② §1 点名的结构性缺陷。P4c 改为：

    传递元件 = 齿轮带（中点 ∓ b/2）+ 键带（中心 ∓ 长度/2）
    符号约定：位置最左的元件是输入（+T），其余是输出（−T_j）
    重叠的带：**包含关系**合并（键在齿轮毂下 = 同一处传递）；
              **部分重叠**（输入自相矛盾）不合并，走叠加式并告警
    只剩一个元件：按"扭矩从轴端进入、在该元件处卸出"处理（from_end）

本门断言：
  ① 旧口径不退化：单键单齿轮仍是 5 段、平台 = T、末段到 ∞
  ② **门 A 严格版**：声明不同连接时 `compute_bending_curves` 的密集曲线与
     `fr_table` **逐位相同**（门 19 在 API 层只按 1e-12 相对容差比，这里是逐位）
  ③ 多键扭矩**真的**用上了全部键（旧实现只用第一条）
  ④ 单元件 → from_end：首段 = 额定扭矩、带内卸载、末段归零、闭环
  ⑤ 带部分重叠 → 曲线仍闭环（叠加式兜底）+ 显式告警
  ⑥ 多输出元件 → 等分并给出"扭矩分配口径"告警
"""
import contextlib
import io
import json
import os
import sys
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
for p in (REPO, os.path.join(REPO, "backend"), HERE):
    sys.path.insert(0, p)

from scenarios import request_body_from_snapshot          # noqa: E402
from fastapi.testclient import TestClient                 # noqa: E402
from app.main import app                                  # noqa: E402
from app.schemas import CalculateRequest                  # noqa: E402
from app.service import build_params                      # noqa: E402
from services.pipeline import run_core                    # noqa: E402
from calculators.bending_moments import compute_bending_curves  # noqa: E402
from calculators.force_calculator import ForceCalculator  # noqa: E402

SCEN = "S1_single_gear_parallel_key"
SNAP = os.path.join(HERE, "snap", f"{SCEN}__golden.json")
P = 7.5
N = 53.7
TMAX = P * 9550.0 / N

checks = 0
fail = 0


def ok(cond, msg, extra=None):
    global checks, fail
    checks += 1
    if not cond:
        fail += 1
        print(f"  ❌ {msg}" + ("" if extra is None else f"  → {extra}"))


def near(a, b, tol, msg):
    ok(abs(a - b) <= tol, msg, f"{a!r} vs {b!r} (Δ={abs(a - b):.3e})")


client = TestClient(app)
BASE, _ = request_body_from_snapshot(SNAP)


def body_with(connections=None, extra_gear=None):
    b = json.loads(json.dumps(BASE))
    if extra_gear is not None:
        g2 = dict(b["gears"][0])
        g2["name"] = "齿轮2"
        g2["position"] = extra_gear
        b["gears"] = b["gears"] + [g2]
    if connections is not None:
        b["notch"]["connections"] = connections
    return b


def post(b):
    with contextlib.redirect_stdout(io.StringIO()):
        r = client.post("/api/calculate", json=b)
    assert r.status_code == 200, r.text[:300]
    return r.json()


def params_of(b):
    """请求 → 跑完核心链的 params（用于直接调计算模块做逐位比对）。"""
    req = CalculateRequest(**b)
    p = build_params(req)
    with contextlib.redirect_stdout(io.StringIO()):
        p, _ = run_core(p)
    return p


def segs(res):
    return [s for s in (res.get("segments") or []) if isinstance(s, dict)]


K_GEAR = {"type": "parallel_key", "position": 242.0, "length": 52.0, "name": "齿轮1座"}
K_IN = {"type": "parallel_key", "position": 100.0, "length": 40.0, "name": "输入键"}
# 部分重叠（既非包含也非分离）的例子：键带 [249,301] 起点落在齿轮带 [216,268] 内、
# 终点落到齿轮带外 —— 这才是"几何自相矛盾"的真正形态。
# （若键带**包含**齿轮带（如 90 长的键），属包含关系 → 按一处传递合并，不算重叠。）
K_PART = {"type": "parallel_key", "position": 275.0, "length": 52.0, "name": "偏置键"}


def main():
    # ---------- ① 旧口径不退化 ----------
    legacy = post(body_with())
    r0 = legacy["results"]
    s = segs(r0)
    ok([x["type"] for x in s] == ["zero", "ramp_up", "constant", "ramp_down", "zero"],
       "① 单键单齿轮仍是 5 段（zero/ramp_up/constant/ramp_down/zero）",
       [x["type"] for x in s])
    near(r0["torque_value"], TMAX, 1e-9, "① torque_value = 9550·P/n")
    near(s[2]["value"], TMAX, 1e-9, "① 平台段 = 额定扭矩")
    ok(s[-1]["end"] == "inf", "① 末段到 ∞（与旧实现同形）", s[-1])
    near(s[0]["end"], 120.0, 1e-9, "① 键带起点 = 键中心 − 键长/2")
    near(s[2]["start"], 160.0, 1e-9, "① 键带终点 = 键中心 + 键长/2")
    ok("torque_elements" not in r0 and "gears_info" not in r0,
       "① 单键单齿轮不挂 gears_info / torque_elements（键集不动 → 金标逐位不变）",
       sorted(k for k in r0 if "torque" in k or "gears" in k))

    # ---------- ② 门 A 严格版：密集弯矩曲线逐位不变 ----------
    ref_curves = compute_bending_curves(params_of(body_with()))
    ref_table = params_of(body_with()).get("fr_table")
    for label, conns in (("空列表", []), ("一条平键@242（齿轮座）", [K_GEAR]),
                         ("两条平键@242+100", [K_GEAR, K_IN]),
                         ("过盈配合", [{"type": "interference", "position": 300.0,
                                     "name": "联轴器"}])):
        p = params_of(body_with(connections=conns))
        cur = compute_bending_curves(p)
        same = all(np.array_equal(np.asarray(ref_curves[k]), np.asarray(cur[k]))
                   for k in ref_curves if isinstance(ref_curves[k], np.ndarray))
        ok(same, f"② 门A 严格：连接[{label}] 密集弯矩曲线逐位不变")
        ok(p.get("fr_table") == ref_table,
           f"② 门A 严格：连接[{label}] fr_table（结点与弯矩值）逐位不变")

    # ---------- ③ 多键扭矩真的用上全部键（旧实现只用第一条） ----------
    two = post(body_with(connections=[K_GEAR, K_IN]))
    r2 = two["results"]
    bounds = sorted({x for x in two["diagrams"]["torque"]["knots"]})
    ok(216.0 in bounds and 268.0 in bounds and 80.0 in bounds and 120.0 in bounds,
       "③ 两条键的带端点都进了扭矩图跳变点（旧实现只有第一条）", bounds)
    ramp_pos = [(x["type"], x["start"], x["end"]) for x in segs(r2)
                if x["type"] in ("ramp_up", "ramp_down")]
    ok(any(a == 80.0 and b == 120.0 for _, a, b in ramp_pos),
       "③ 第二条键的带也有自己的斜坡段", ramp_pos)
    ok(sum(1 for _ in ramp_pos) == 2, "③ 恰好两段斜坡（一进一出）", ramp_pos)
    near(r2["torque_split"]["sink_total"], TMAX, 1e-6, "③ 输出扭矩合计 = 额定扭矩（闭环）")
    ok(r2["torque_split"]["balanced"] is True, "③ 标注为闭环")

    # ---------- ④ 单元件 → from_end ----------
    one = post(body_with(connections=[K_GEAR]))
    r1 = one["results"]
    s1 = segs(r1)
    ok(r1["torque_split"]["mode"] == "from_end",
       "④ 只声明齿轮座键 → 按'扭矩从轴端进入、在此卸出'处理", r1["torque_split"]["mode"])
    ok([x["type"] for x in s1] == ["constant", "ramp_down", "zero"],
       "④ 分段 = constant(额定扭矩) → ramp_down(齿轮座带) → zero", [x["type"] for x in s1])
    near(s1[0]["value"], TMAX, 1e-9, "④ 首段值 = 额定扭矩（沿轴传过来）")
    near(s1[1]["from"], TMAX, 1e-9, "④ 键带起点 = 额定扭矩")
    near(s1[1]["to"], 0.0, 1e-12, "④ 键带终点 = 0")
    ok(r1["torque_split"]["balanced"] is True, "④ 闭环")
    w1 = " ".join(one.get("warnings") or [])
    ok("端部" in w1 or "轴端" in w1, "④ 告警说明该元件按输出处理（扭矩从轴端离开）", w1[:160])

    # ---------- ⑤ 带部分重叠 → 叠加式兜底 + 告警 ----------
    ov = post(body_with(connections=[K_PART]))     # 键带 [249,301] 与齿轮带 [216,268] 交错
    r3 = ov["results"]
    ok(r3["torque_split"]["overlap"] is True, "⑤ 偏置键 ∩ 齿轮带 → 标注为带重叠")
    # 曲线必须闭环：最后一个元件带之后扭矩回到 0
    tf = params_of(body_with(connections=[K_PART]))["torque_func"]
    near(float(tf(400.0)), 0.0, 1e-6, "⑤ 重叠输入下曲线仍闭环（末端 = 0）")
    w3 = " ".join(ov.get("warnings") or [])
    ok("重叠" in w3, "⑤ 带重叠有显式告警", w3[:200])

    # ---------- ⑥ 多输出元件 → 等分 + 口径告警 ----------
    multi = post(body_with(extra_gear=80.0))
    r4 = multi["results"]
    els = r4.get("torque_elements") or []
    sinks = [e for e in els if e.get("role") == "out"]
    ok(len(sinks) >= 2, "⑥ 双齿轮 + 单键 → 至少两个输出元件", els)
    ok(r4["torque_split"]["mode"] == "equal", "⑥ 按等分处理", r4["torque_split"]["mode"])
    share = TMAX / len(sinks)
    for e in sinks:
        near(e["torque"], share, 1e-6, f"⑥ 输出元件 {e['name']} 分到等分扭矩")
    tf4 = params_of(body_with(extra_gear=80.0))["torque_func"]
    near(float(tf4(400.0)), 0.0, 1e-6, "⑥ 多输出下曲线闭环")
    w4 = " ".join(multi.get("warnings") or [])
    ok("扭矩分配口径" in w4, "⑥ 有扭矩分配口径告警", w4[:200])
    ok("等分" in w4, "⑥ 告警说明是等分（不静默假设）", w4[:200])
    # 覆盖：第 2 个齿轮真的进了扭矩模型（旧实现只有第 1 个）
    ok(len(r4.get("gears_info") or []) == 2, "⑥ gears_info 给出两只齿轮")
    ok(54.0 in set(multi["diagrams"]["torque"]["knots"]),
       "⑥ 齿轮2 的带端点进了扭矩图", multi["diagrams"]["torque"]["knots"])

    # ---------- ⑦ 齿轮座与键带重合 → 合并为一处（不重复卸载） ----------
    same_place = post(body_with(connections=[K_GEAR], extra_gear=300.0))
    els7 = same_place["results"].get("torque_elements") or []
    merged = [e for e in els7 if e.get("merged")]
    ok(len(merged) == 1 and "齿轮1座" in merged[0]["merged"],
       "⑦ 齿轮座键与齿轮带重合 → 合并为一个元件（不做两次卸载）",
       json.dumps(els7, ensure_ascii=False)[:200])
    tf7 = params_of(body_with(connections=[K_GEAR], extra_gear=300.0))["torque_func"]
    near(float(tf7(400.0)), 0.0, 1e-6, "⑦ 合并后闭环")

    print(f"\n[P4c 扭矩模型] 检查 {checks} 条 · 失败 {fail} 条")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
