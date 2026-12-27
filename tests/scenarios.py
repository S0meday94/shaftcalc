# tests/scenarios.py
"""
工况夹具：把桌面版快照（tests/snap/*__before.json）里的 params 反解成
API 请求体，保证「同一份输入喂桌面版与 API」——这是 W2 金标回归的前提。

用法:
    from scenarios import request_body_from_snapshot
    body = request_body_from_snapshot("tests/snap/S1_single_gear_parallel_key__before.json")
"""
import json
import os

from models.load_model import LoadType, default_ext_load_name

_HERE = os.path.dirname(os.path.abspath(__file__))


def _val(x, default=0.0):
    """快照里的 {"__float__": "..."} → float"""
    if isinstance(x, dict):
        if "__float__" in x:
            return float(x["__float__"])
        if "__ndarray__" in x:
            return [float(v) for v in x["__ndarray__"]]
    if isinstance(x, (int, float)):
        return float(x)
    return default


def _enum_name(x):
    """'LoadType.RADIAL' → 'RADIAL'"""
    return str(x).split(".")[-1] if isinstance(x, str) else x


_KIND = {"RADIAL": "radial", "AXIAL": "axial", "MOMENT": "moment"}
# 请求体里的 type 字符串 → LoadType（只为取默认名，保证与桌面归一化层同名）
_KIND_TO_LOADTYPE = {"radial": LoadType.RADIAL, "axial": LoadType.AXIAL,
                     "moment": LoadType.MOMENT}

def request_body_from_snapshot(path, scenario=None):
    """从桌面版快照构造 /api/calculate 请求体。"""
    if not os.path.isabs(path):
        path = os.path.join(_HERE, path)
    snap = json.load(open(path, encoding="utf-8"))
    p = snap["params"]

    def g(key, default=0.0):
        return _val(p.get(key), default)

    body = {
        "shaft": {
            "material": p.get("material", "1C45"),
            "power_kW": g("Load_power"),
            "speed_rpm": g("Load_rev"),
            "direction": p.get("Load_direction", "顺时针"),
            "segments": [
                {"length": _val(s["length"]), "diameter": _val(s["diameter"]),
                 "inner": _val(s["inner"]), "deff": _val(s["deff"]), "Rz": _val(s["Rz"])}
                for s in p["shaft_segments"]
            ],
        },
        "bearings": {},
        "gears": [],
        "ext_loads": [],
        "notch": {},
        "stress_types": {
            "axial": p.get("axial_stress_type", "脉动"),
            "torsion": p.get("torsion_stress_type", "脉动"),
            "bending": p.get("bending_stress_type", "交变"),
            "Kzd": g("Kzd", 1.0), "Kt": g("Kt", 1.0), "Kb": g("Kb", 1.0),
        },
    }

    for side in ("DE", "NDE"):
        body["bearings"][side] = {
            "position": g(f"{side}_bearing_pos"),
            "group": p.get(f"{side}_bearing_group", "圆锥滚子轴承"),
            "mounting": p.get(f"{side}_bearing_mounting", "正装"),
            "mounting_style": p.get(f"{side}_bearing_mountingstyle", "单侧固定"),
            "T": g(f"{side}_bearing_T", 26.25),
            "a": g(f"{side}_bearing_a", 25.0),
            "e": g(f"{side}_bearing_e", 0.42),
            "Y": g(f"{side}_bearing_Y", 1.43),
            "a_ball": g(f"{side}_bearing_a_ball", 25.0),
            "R": g(f"{side}_bearing_R", 0.5),
        }

    # 齿轮：优先用列表模型（重构后快照里有 gears）；baseline 快照没有，则用旧扁平键还原
    gear_list = p.get("gears") or []
    if gear_list:
        for gear in gear_list:
            body["gears"].append({
                "name": gear.get("name", "齿轮1"),
                "position": _val(gear["position"]),
                "z": int(_val(gear["z"])),
                "mn": _val(gear["mn"]),
                "alpha_n": g("gear_alpha_n", 20.0),
                "beta_n": _val(gear["beta_n"]),
                "b": _val(gear["b"]),
                "hand": p.get("gear_direction", "右旋"),
                "power_kW": _val(gear.get("power")) or None,
            })
    elif p.get("gear_z"):
        body["gears"].append({
            "name": "齿轮1",
            "position": g("gear_pos"),
            "z": int(g("gear_z")),
            "mn": g("gear_mn"),
            "alpha_n": g("gear_alpha_n", 20.0),
            "beta_n": g("gear_beta_n", 15.0),
            "b": g("gear_b"),
            "hand": p.get("gear_direction", "右旋"),
            "power_kW": g("Load_power") or None,
        })

    # 外部载荷：同样优先列表模型，其次旧扁平键
    ext_list = p.get("ext_loads") or []
    if ext_list:
        for load in ext_list:
            body["ext_loads"].append({
                "type": _KIND.get(_enum_name(load.get("load_type")), "radial"),
                "position": _val(load["position"]) if load.get("position") is not None else None,
                "magnitude": _val(load.get("magnitude")),
                "name": load.get("name", ""),
            })
    else:
        for kind, mag_key, pos_key in (("radial", "Ext_force_radial", "Ext_force_radial_pos"),
                                       ("axial", "Ext_force_axial", None),
                                       ("moment", "Ext_bending", "Ext_bending_pos")):
            mag = g(mag_key)
            if mag != 0.0:
                body["ext_loads"].append({
                    "type": kind,
                    "position": g(pos_key) if pos_key else None,
                    "magnitude": mag,
                    # 缺省名取**同一来源**（models.load_model），否则会出现
                    # 夹具造 F_moment、桌面归一化层叫 M_bending 的假差异
                    "name": default_ext_load_name(_KIND_TO_LOADTYPE[kind]),
                })

    notch_keys = ["key_type", "undercut_standard", "parallel_key_count",
                  "parallel_key_pos", "parallel_key_len",
                  "splined_key_pos", "splined_key_len", "splined_key_d", "splined_key_z", "splined_key_b",
                  "u_notch_pos", "u_notch_t", "u_notch_r",
                  "v_notch_pos", "v_notch_t",
                  "rect_notch_pos", "rect_notch_t", "rect_notch_m", "rect_notch_r",
                  "trans_hole_pos", "trans_hole_r"]
    for k in notch_keys:
        if k in ("key_type", "undercut_standard", "parallel_key_count"):
            body["notch"][k] = p.get(k)
        else:
            body["notch"][k] = g(k)

    return body, snap


SCENARIOS = [
    "S0_default_shaft_key",
    "S1_single_gear_parallel_key",
    "S2_gear_plus_ext_load",
    "S3_splined_key_notch",
    # W4 追加：补齐横向销孔 / 矩形缺口两条缺口计算路径（此前 4 工况从未触发）
    "S4_transverse_hole_notch",
    "S5_rect_notch",
]
