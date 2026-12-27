# tests/test_input_validation_and_hole.py
"""入口校验 + 横向销孔净截面 + 组合平均应力口径（2026-12-27，门 31）

四条修复的护栏：
  ① 横向销孔：`stress_calculator` 读 `trans_hole_pos/r`（原读 transverse_hole_* 恒 0），
     应力链也用净截面属性（A/W/Wp 变小）；API 的 transverse_hole 安全系数随之变化。
  ② 组合平均应力 `sigma_mv`：改为**带符号 von Mises** sign(σ)·√(σ²+3τ²)
     （原式 σ<0 时 √(σ²−3τ²)，扭转会"减小"压缩等效应力；且 H=0 时除零）。
     覆盖拉伸 / 压缩 / 纯扭转 / 压缩+扭转 / H=0 边界。
  ③ 空心轴非法内径 inner ≥ diameter：Pydantic 模型级 422 + 计算器层抛错（桌面同源），
     不再静默把内径置 0 当实心轴。
  ④ 缺口/连接：schema 按类型交叉校验（缺 position/length/dBK/z/b → 422）；
     轴范围越界 / 同组参数不齐 / 净截面不成立 → 400 带字段定位；
     apply_notch_settings 失败写进 warnings（不再只 print）。
"""
import contextlib
import io
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
for p in (REPO, os.path.join(REPO, "backend"), HERE):
    sys.path.insert(0, p)

from scenarios import request_body_from_snapshot  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402
from app.schemas import CalculateRequest  # noqa: E402
from app.service import build_params  # noqa: E402
from services.pipeline import run_core  # noqa: E402
from services.notch_setup import apply_notch_settings  # noqa: E402
from calculators.shaft_calculator import ShaftCalculator  # noqa: E402
from calculators.stress_calculator import combined_mean_stress  # noqa: E402

SNAP = os.path.join(HERE, "snap", "S4_transverse_hole_notch__golden.json")

fail = 0
checks = 0


def ok(cond, msg, extra=None):
    global fail, checks
    checks += 1
    if not cond:
        fail += 1
        print(f"  ❌ {msg}" + ("" if extra is None else f"  → {extra}"))


def post(client, body):
    with contextlib.redirect_stdout(io.StringIO()):
        r = client.post("/api/calculate", json=body)
    return r.status_code, r.json()


def calc_chain(body):
    """进程内跑核心链（拿 stress_results / params）。"""
    req = CalculateRequest(**body)
    params = build_params(req)
    with contextlib.redirect_stdout(io.StringIO()):
        params, chain = run_core(params)
    return params, chain


def stress_near(chain, pos, tol=1.0):
    for e in chain.stress_calculator.stress_results:
        if abs(float(e["position"]) - pos) <= tol:
            return e
    return None


def main():
    client = TestClient(app)
    base, _ = request_body_from_snapshot(SNAP)

    def variant(**notch):
        b = json.loads(json.dumps(base))
        b["notch"].update(notch)
        return b

    # ================================================================
    # ① 横向销孔：字段名统一 + 应力链净截面
    # ================================================================
    D = 55.0      # 242 mm 处轴径（第 3 段）
    r = 3.0
    hole_body = variant(trans_hole_pos=242.0, trans_hole_r=r)
    solid_body = variant(trans_hole_pos=0.0, trans_hole_r=0.0)

    _, c_hole = calc_chain(hole_body)
    _, c_solid = calc_chain(solid_body)
    e_h = stress_near(c_hole, 242.0)
    e_s = stress_near(c_solid, 242.0)
    ok(e_h is not None and e_s is not None, "销孔位置 242mm 有应力条目")

    exp_A = math.pi / 4.0 * D**2 - D * (2 * r)
    exp_W = math.pi / 32.0 * D**3 - r * D**2 / 3.0
    exp_Wp = math.pi / 16.0 * D**3 - r * D**2 / 3.0
    ok(abs(e_h["area"] - exp_A) < 1e-9, "销孔处净面积 == π/4·d² − d·(2r)", e_h["area"])
    ok(abs(e_h["bending_section_modulus"] - exp_W) < 1e-6, "销孔处抗弯截面系数 == 净截面", e_h["bending_section_modulus"])
    ok(abs(e_h["torsion_section_modulus"] - exp_Wp) < 1e-6, "销孔处抗扭截面系数 == 净截面", e_h["torsion_section_modulus"])
    ok(e_h["area"] < e_s["area"], "有销孔 → 面积小于实心轴", (e_h["area"], e_s["area"]))
    ok(e_h["bending_section_modulus"] < e_s["bending_section_modulus"],
       "有销孔 → 抗弯截面系数小于实心轴")
    ok(e_h["torsion_section_modulus"] < e_s["torsion_section_modulus"],
       "有销孔 → 抗扭截面系数小于实心轴")
    ok(e_h["sigma_mv"] != e_s["sigma_mv"] or e_h["tau_tm"] != e_s["tau_tm"],
       "有销孔 → 该处应力结果发生变化（净截面参与计算）",
       (e_h["sigma_mv"], e_s["sigma_mv"]))

    # API 层：transverse_hole 安全系数必须存在，且大销孔比小销孔更危险（SF 更低）
    st_h, j_h = post(client, hole_body)
    ok(st_h == 200 and j_h.get("ok") is True, "带销孔请求 200", st_h)
    sf_h = (j_h.get("safety_factors") or {}).get("transverse_hole")
    ok(bool(sf_h), "带销孔 → safety_factors 有 transverse_hole 条目")
    if sf_h:
        ok(abs(float(sf_h.get("area", -1)) - exp_A) < 1e-6,
           "API transverse_hole 条目的 area == 净面积", sf_h.get("area"))
        ok(float(sf_h.get("SF")) < float("inf"), "销孔处 SF 为有限值（有应力）", sf_h.get("SF"))
    tiny = variant(trans_hole_pos=242.0, trans_hole_r=0.001)
    st_t, j_t = post(client, tiny)
    sf_t = (j_t.get("safety_factors") or {}).get("transverse_hole") if st_t == 200 else None
    ok(bool(sf_h) and bool(sf_t) and float(sf_h["SF"]) < float(sf_t["SF"]),
       "销孔越大 → 销孔处 SF 越低（净截面生效方向正确）",
       (sf_h and sf_h.get("SF"), sf_t and sf_t.get("SF")))

    # 旧参数名回退：legacy_params 风格（transverse_hole_*）仍能识别
    b_legacy = variant(trans_hole_pos=0.0, trans_hole_r=0.0)
    _, c_leg = calc_chain(b_legacy)
    # 直接测函数：transverse_hole_* 只在 trans_hole_* 缺失时生效
    from calculators.stress_calculator import StressCalculator
    sc = StressCalculator()
    ok(sc._get_transverse_hole_at_position(242.0, {"transverse_hole_pos": 242.0, "transverse_hole_r": r}) == 2 * r,
       "legacy 字段名 transverse_hole_* 仍可回退识别")
    ok(sc._get_transverse_hole_at_position(242.0, {"trans_hole_pos": 242.0, "trans_hole_r": r}) == 2 * r,
       "统一字段名 trans_hole_* 被识别")

    # ================================================================
    # ② 组合平均应力 sigma_mv：带符号 von Mises
    # ================================================================
    def close(a, b, tol=1e-9):
        return abs(a - b) <= tol * max(1.0, abs(b))

    H, mv, tmv = combined_mean_stress(100.0, 0.0)
    ok(close(mv, 100.0), "拉伸 σ=100,τ=0 → σ_mv=+100", mv)
    ok(close(tmv, 100.0 / math.sqrt(3)), "拉伸 → τ_mv=σ_mv/√3", tmv)

    H, mv, tmv = combined_mean_stress(100.0, 20.0)
    ok(close(mv, math.sqrt(100**2 + 3 * 20**2)), "拉+扭 → √(σ²+3τ²)", mv)

    H, mv, tmv = combined_mean_stress(-100.0, 0.0)
    ok(close(mv, -100.0), "压缩 σ=-100,τ=0 → σ_mv=-100", mv)
    ok(tmv == 0.0, "σ_mv<0 → τ_mv=0（下游约定）", tmv)

    H, mv, tmv = combined_mean_stress(-100.0, 20.0)
    ok(close(mv, -math.sqrt(100**2 + 3 * 20**2)), "压+扭 → −√(σ²+3τ²) = −105.8303", mv)
    ok(close(mv, -105.8300524426, 1e-6), "与题给算例一致 −105.83", mv)
    ok(not close(mv, -93.808316, 1e-4), "不再是旧式 −93.81（√(σ²−3τ²)）", mv)
    ok(close(H, -100.0**2 + 3 * 20.0**2), "H 诊断量仍按原式 = −8800", H)

    H, mv, tmv = combined_mean_stress(0.0, 20.0)
    ok(close(mv, math.sqrt(3) * 20.0), "纯扭转 σ=0,τ=20 → σ_mv=+√3·20≈34.641", mv)
    ok(close(tmv, 20.0), "纯扭转 → τ_mv=τ_tm=20", tmv)

    tau_h0 = 57.735026918962575          # 3τ² 精确等于 (−100)² ⇒ 旧式 H 恰为 0
    try:
        H, mv, tmv = combined_mean_stress(-100.0, tau_h0)
        ok(H == 0.0, "H=0 边界向量：H 确实精确为 0", H)
        ok(close(mv, -math.sqrt(10000.0 + 3 * tau_h0**2)), "H=0 且 σ<0 → −√(σ²+3τ²)≈−141.42", mv)
        ok(close(mv, -math.sqrt(2.0) * 100.0, 1e-6), "H=0 边界 → −141.421", mv)
    except ZeroDivisionError:
        ok(False, "H=0 且 σ<0 不得除零")

    # ================================================================
    # ③ 空心轴：inner ≥ diameter 拒绝
    # ================================================================
    for bad_inner, label in ((55.0, "inner==diameter"), (65.0, "inner>diameter"), (-1.0, "inner<0")):
        b = json.loads(json.dumps(base))
        b["shaft"]["segments"][2]["diameter"] = 55.0
        b["shaft"]["segments"][2]["inner"] = bad_inner
        st, j = post(client, b)
        ok(st == 422, f"{label} → 422", (st, str(j)[:120]))
        if st == 422:
            errs = j.get("errors") or []
            ok(any("shaft.segments.2" in (e.get("field") or "") for e in errs),
               f"{label} → 字段定位到 shaft.segments.2", errs[:2])
            if bad_inner >= 0:
                ok(any("inner" in e.get("message", "") and "diameter" in e.get("message", "") for e in errs),
                   f"{label} → 文案点名 inner/diameter", errs[:1])

    # 合法空心轴仍可算，且截面按空心公式
    b_ok = json.loads(json.dumps(base))
    b_ok["shaft"]["segments"][2]["diameter"] = 55.0
    b_ok["shaft"]["segments"][2]["inner"] = 20.0
    st, j = post(client, b_ok)
    ok(st == 200, "inner<diameter 合法空心轴 → 200", (st, str(j)[:150]))
    if st == 200:
        sp = j["results"].get("shaft_section_properties") or []
        seg3 = [s for s in sp
                if abs(float(s.get("position", -1)) - 200.0) < 1e-6
                and abs(float(s.get("diameter", 0)) - 55.0) < 1e-6]
        exp = math.pi / 4.0 * (55.0**2 - 20.0**2)
        ok(bool(seg3) and abs(float(seg3[0]["area"]) - exp) < 1e-6,
           "合法空心轴 → 面积 = π/4·(d²−inner²)", seg3[:1] and seg3[0].get("area"))

    # 计算器层（桌面同源）也不静默回退
    try:
        ShaftCalculator().calculate_shaft_section_properties(
            [{"length": 100.0, "diameter": 45.0, "inner": 45.0, "deff": 45.0, "Rz": 25.0}])
        ok(False, "计算器层 inner>=d 必须抛 ValueError（不再置 0 当实心轴）")
    except ValueError as e:
        ok("inner" in str(e), "计算器层 inner>=d 抛 ValueError 且提到 inner", str(e)[:80])

    # ================================================================
    # ④ 缺口/连接校验与失败可见
    # ================================================================
    # 4a schema：按类型交叉校验
    b = json.loads(json.dumps(base))
    b["notch"]["connections"] = [{"type": "parallel_key", "name": "缺项键", "position": None, "length": None}]
    st, j = post(client, b)
    ok(st == 422, "平键缺 position/length → 422", (st, str(j)[:150]))
    if st == 422:
        errs = j.get("errors") or []
        ok(any("notch.connections.0" in (e.get("field") or "") for e in errs),
           "缺项错误字段定位到 notch.connections.0", errs[:1])
        ok(any("position" in e.get("message", "") and "length" in e.get("message", "") for e in errs),
           "缺项文案点名 position/length", errs[:1])

    b = json.loads(json.dumps(base))
    b["notch"]["connections"] = [{"type": "splined", "position": 242.0, "length": 52.0, "name": "缺花键参数"}]
    st, j = post(client, b)
    ok(st == 422, "花键缺 dBK/z/b → 422", (st, str(j)[:120]))
    if st == 422:
        msg = " ".join(e.get("message", "") for e in (j.get("errors") or []))
        ok(all(k in msg for k in ("dBK", "z", "b")), "花键缺项文案点名 dBK/z/b", msg[:120])

    # 4b 轴范围越界 → 400 + 字段
    b = json.loads(json.dumps(base))
    b["notch"]["connections"] = [{"type": "parallel_key", "name": "越界键", "position": 9999.0, "length": 40.0}]
    st, j = post(client, b)
    ok(st == 400, "连接中心超出轴长 → 400", (st, str(j)[:150]))
    if st == 400:
        errs = j.get("errors") or []
        ok(any(e.get("field") == "notch.connections.0.position" for e in errs),
           "越界 → field=notch.connections.0.position", errs[:1])
        ok(any("超出轴范围" in e.get("message", "") for e in errs), "越界文案说明轴范围", errs[:1])

    b = json.loads(json.dumps(base))
    b["notch"]["connections"] = [{"type": "parallel_key", "name": "出头键", "position": 5.0, "length": 40.0}]
    st, j = post(client, b)
    ok(st == 400, "键带 [−15, 25] 超出轴端 → 400", (st, str(j)[:150]))
    if st == 400:
        errs = j.get("errors") or []
        ok(any(e.get("field") == "notch.connections.0.length" for e in errs),
           "带区间越界 → field=notch.connections.0.length", errs[:1])

    # 4c 旧字段路径：越界 / 参数不齐 / 缺口过深
    b = variant(parallel_key_pos=9999.0, parallel_key_len=40.0)
    st, j = post(client, b)
    ok(st == 400 and any(e.get("field", "").startswith("notch.parallel_key") for e in (j.get("errors") or [])),
       "旧字段平键越界 → 400 且定位到 notch.parallel_key_*", (st, str(j)[:150]))

    b = variant(u_notch_pos=200.0, u_notch_t=0.0, u_notch_r=0.0)
    st, j = post(client, b)
    ok(st == 400, "U 缺口只给位置（t/r=0，原会静默跳过）→ 400", (st, str(j)[:120]))
    if st == 400:
        ok(any(e.get("field") == "notch.u_notch_t" for e in (j.get("errors") or [])),
           "参数不齐 → 指向缺失字段 notch.u_notch_t", (j.get("errors") or [])[:1])

    b = variant(trans_hole_pos=100.0, trans_hole_r=30.0)
    st, j = post(client, b)
    ok(st == 400 and any(e.get("field") == "notch.trans_hole_r" for e in (j.get("errors") or [])),
       "销孔 2r ≥ 轴径 → 400 指向 notch.trans_hole_r", (st, str(j)[:120]))

    # 4d apply_notch_settings 不再只 print：失败进 errors 列表
    class _NoGeom:
        def set_undercut_standard(self, _): pass
        def set_parallel_keys(self, keys):
            raise ValueError("平键中心位置 9999.0 超出轴范围 [0, 400.00]")
        def set_splined_keys(self, keys): pass
        def set_u_notch(self, *a): pass
        def set_v_notch(self, *a): pass
        def set_rectangle_notch(self, *a): pass
        def set_transverse_hole(self, *a): pass

    errs = []
    with contextlib.redirect_stdout(io.StringIO()):
        out = apply_notch_settings(_NoGeom(), {
            "connections": [{"type": "parallel_key", "position": 9999.0, "length": 40.0}]},
            errors=errs)
    ok(out is errs and len(errs) == 1 and "平键设置失败" in errs[0],
       "apply_notch_settings 失败 → 写进 errors（不再只 print）", errs)

    # 合法请求不应出现"缺口/连接设置失败"告警
    st, j = post(client, base)
    ok(st == 200, "S4 基准请求 200", st)
    w = " ".join(j.get("warnings") or [])
    ok("缺口/连接设置失败" not in w, "合法请求无缺口设置失败告警", w[:160])

    print(f"\n[入口校验/销孔/σ_mv] 检查 {checks} 条 · 失败 {fail} 条")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
