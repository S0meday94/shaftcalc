# -*- coding: utf-8 -*-
"""退刀槽净截面口径对拍：d_notch = d_small - 2*t1，A/W/Wp 三者一起缩放。
只读探针，不改任何代码。"""
import contextlib, io, json, math, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
for p in (HERE, REPO, os.path.join(REPO, "backend")):
    if p not in sys.path:
        sys.path.insert(0, p)

from scenarios import request_body_from_snapshot
from fastapi.testclient import TestClient
from app.main import app
client = TestClient(app)

PRESET_SEGMENTS = [
    {"length": 120.0, "diameter": 60, "inner": 0, "deff": 80, "Rz": 25},
    {"length": 78.0, "diameter": 70, "inner": 0, "deff": 80, "Rz": 25},
    {"length": 44.0, "diameter": 72, "inner": 0, "deff": 80, "Rz": 25},
    {"length": 57.57, "diameter": 79, "inner": 0, "deff": 80, "Rz": 25},
    {"length": 23.25, "diameter": 70, "inner": 0, "deff": 80, "Rz": 25},
]

body, _ = request_body_from_snapshot(
    os.path.join(HERE, "snap", "S1_single_gear_parallel_key__golden.json"))
body = json.loads(json.dumps(body))
body["shaft"]["segments"] = PRESET_SEGMENTS
body["gears"][0]["position"] = 216.0
body["bearings"]["DE"]["position"] = 164.03
body["bearings"]["NDE"]["position"] = 312.7
body["notch"]["connections"] = [{"type": "parallel_key", "position": 140.0,
                                 "length": 40.0, "attached_to": "", "name": "键1"}]

def post(b):
    with contextlib.redirect_stdout(io.StringIO()):
        r = client.post("/api/calculate", json=b)
    assert r.status_code == 200, r.text[:300]
    return r.json()

def num(x):
    if isinstance(x, dict) and "__float__" in x:
        return float(x["__float__"].replace("np.float64(", "").rstrip(")"))
    return x

for std in ("DIN509E", "-"):
    b = json.loads(json.dumps(body))
    b["notch"]["undercut_standard"] = std
    res = post(b)
    print(f"\n================ undercut_standard = {std!r} ================")
    print(f"{'截面':<12}{'小端':>7}{'t1':>6}{'净直径':>9}{'A':>14}{'W':>14}{'SF':>12}")
    ok = True
    for k, v in sorted(res["safety_factors"].items()):
        if not k.startswith("undercut"):
            continue
        d_small = num(v["d_small"]); t = num(v["t"]); d_large = num(v["d_large"])
        t1 = t - (d_large - d_small) / 2.0
        d_net = d_small - 2 * t1
        A_exp = math.pi / 4 * d_net ** 2
        W_exp = math.pi / 32 * d_net ** 3
        Wp_exp = math.pi / 16 * d_net ** 3
        A, W, Wp = num(v["area"]), num(v["bending_section_modulus"]), num(v["torsion_section_modulus"])
        d_got = num(v["diameter"])
        line_ok = (abs(d_got - d_net) < 1e-9 and abs(A - A_exp) < 1e-9
                   and abs(W - W_exp) < 1e-9 and abs(Wp - Wp_exp) < 1e-9)
        ok &= line_ok
        sf = v['SF']
        sf_txt = f"{sf:.4f}" if isinstance(sf, (int, float)) else str(sf)
        print(f"{k:<12}{d_small:>7.2f}{t1:>6.2f}{d_got:>9.2f}{A:>14.6f}{W:>14.6f}{sf_txt:>12}"
              f"   {'√' if line_ok else 'X'}")
    print(f"  → 净截面口径逐位{'一致 ✓' if ok else '不一致 ❌'}")
    if std == "DIN509E":
        print("  旧口径（改动前，供对比）: undercut_2@198 SF=7.61126094687844 / undercut_4@299.57 A=4901.669937763475(误用小端) ")
