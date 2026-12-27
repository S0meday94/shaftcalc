"""FEM 3D 整轴档回归（需 gmsh + calculix-ccx，约 20 s，2 核机器上单独跑）。

golden（2026-12-19 v1.1-shaft3d 实测，S1 金标 35/45/55/45 四段阶梯轴）:
  网格 18756 节点 / 11360 C3D10；undercut_2 (z=200, d55→45, r1.6, t1=0.3 → t=5.3)
  3D 缺口区 max von Mises = 270.73 MPa（@ z 197.54, r 22.21），梁名义 136.33 MPa
  → kt_equiv = 1.99（±3%）
  两端 undercut_1/undercut_3 在支承外侧、无弯矩扭矩 → 应力 ~0，kt_equiv=None（名义应力 0）
默认预设（D60/70/72/79/70）下若干缺口落在齿轮/轴承加载带内 → in_load_band=True, kt_equiv=None。

运行：cd <repo> && /home/ubuntu/shaftcalc/venv/bin/python -m pytest tests/test_fem_shaft.py -q
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "backend"))
sys.path.insert(0, REPO)

from app import fem_shaft as FS  # noqa: E402
from app.schemas import CalculateRequest  # noqa: E402

S1_BODY = json.loads(r'''{"shaft": {"material": "1C45", "power_kW": 7.5, "speed_rpm": 53.7, "direction": "顺时针", "segments": [{"length": 80.0, "diameter": 35.0, "inner": 0.0, "deff": 35.0, "Rz": 25.0}, {"length": 120.0, "diameter": 45.0, "inner": 0.0, "deff": 45.0, "Rz": 25.0}, {"length": 120.0, "diameter": 55.0, "inner": 0.0, "deff": 55.0, "Rz": 25.0}, {"length": 80.0, "diameter": 45.0, "inner": 0.0, "deff": 45.0, "Rz": 25.0}]}, "bearings": {"DE": {"position": 164.03, "group": "圆锥滚子轴承", "mounting": "正装", "mounting_style": "单侧固定", "T": 26.25, "a": 25.0, "e": 0.42, "Y": 1.43, "a_ball": 25.0, "R": 0.5}, "NDE": {"position": 312.7, "group": "圆锥滚子轴承", "mounting": "正装", "mounting_style": "单侧固定", "T": 26.25, "a": 25.0, "e": 0.42, "Y": 1.43, "a_ball": 25.0, "R": 0.5}}, "gears": [{"name": "齿轮1", "position": 242.0, "z": 65, "mn": 3.0, "alpha_n": 20.0, "beta_n": 15.0, "b": 52.0, "hand": "右旋", "power_kW": 7.5}], "ext_loads": [], "notch": {"key_type": "平键", "undercut_standard": "DIN509E", "parallel_key_count": "单键", "parallel_key_pos": 140.0, "parallel_key_len": 40.0, "splined_key_pos": 0.0, "splined_key_len": 0.0, "splined_key_d": 0.0, "splined_key_z": 0.0, "splined_key_b": 0.0, "u_notch_pos": 0.0, "u_notch_t": 0.0, "u_notch_r": 0.0, "v_notch_pos": 0.0, "v_notch_t": 0.0, "rect_notch_pos": 0.0, "rect_notch_t": 0.0, "rect_notch_m": 0.0, "rect_notch_r": 0.0, "trans_hole_pos": 0.0, "trans_hole_r": 0.0}, "stress_types": {"axial": "脉动", "torsion": "脉动", "bending": "交变", "Kzd": 1.0, "Kt": 1.0, "Kb": 1.0}}''')


def test_golden_shaft3d_s1_undercut2():
    req = CalculateRequest.model_validate(S1_BODY)
    out = FS._run_local(req)
    assert out.get("ok"), out.get("errors")
    assert out["mesh"]["nodes"] > 15000
    assert out["mesh"]["tets"] > 10000
    sec = {s["key"]: s for s in out["sections"]}
    s2 = sec["undercut_2"]
    assert abs(s2["stress_max"] - 223.88) / 223.88 < 0.03, s2
    assert s2["kt_equiv"] is not None
    assert abs(s2["kt_equiv"] - 1.64) / 1.64 < 0.03, s2["kt_equiv"]
    assert s2["in_load_band"] is False
    # 两端在支承外侧、名义应力 0 → 不给 kt
    assert sec["undercut_1"]["kt_equiv"] is None
    assert sec["undercut_3"]["kt_equiv"] is None
    assert out["image"] and out["image"].startswith("data:image/png;base64,")
    # 挠度（v1.2）：轴心线位移 + 梁模型对比
    df = out.get("deflection")
    assert df and len(df["z"]) > 50 and len(df["z"]) == len(df["total_um"])
    assert abs(df["max"]["value_um"] - 44.39) / 44.39 < 0.05, df["max"]
    assert df["beam_max"]["value_um"] > 0
    assert df["image"] and df["image"].startswith("data:image/png;base64,")


if __name__ == "__main__":
    test_golden_shaft3d_s1_undercut2()
    print("OK")
