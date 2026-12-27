# 实验：多齿轮输入在"当前实现"下的行为（不修改任何代码，只观测）
# 目的：判断 建议① P4（多齿轮轴向力 / 疲劳缺口映射 / 扭矩图）未完成时，
#       接口是否会"静默给出不完整结果"。
import json, os, sys, io, contextlib

REPO = "/home/ubuntu/engineering/din743_calc/src/DIN743 calc"
for p in (REPO, os.path.join(REPO, "backend"), os.path.join(REPO, "tests")):
    sys.path.insert(0, p)

from scenarios import request_body_from_snapshot
from fastapi.testclient import TestClient
from app.main import app

client = TestClient(app)
snap = os.path.join(REPO, "tests", "snap", "S1_single_gear_parallel_key__before.json")
body, _ = request_body_from_snapshot(snap)
print("齿轮1:", {k: body["gears"][0][k] for k in ("position", "z", "mn", "b")})

def run(b):
    with contextlib.redirect_stdout(io.StringIO()):
        r = client.post("/api/calculate", json=b)
    return r

r1 = run(body)
p1 = r1.json()

b2 = json.loads(json.dumps(body))
g2 = dict(b2["gears"][0])
g2["name"] = "齿轮2"
g2["position"] = 80.0            # 放到另一处（原齿轮 position=242 → 合力点 216）
b2["gears"] = b2["gears"] + [g2]
r2 = run(b2)
p2 = r2.json()

print("\nHTTP:", r1.status_code, r2.status_code, "| ok:", p1.get("ok"), p2.get("ok"))
print("warnings(2齿轮):", p2.get("warnings"))

def keys(p):
    return set(p.get("safety_factors", {}).keys())

sf1, sf2 = keys(p1), keys(p2)
print("\n---- 结论对比 ----")
print("meta.gears              :", p1["meta"]["gears"], "→", p2["meta"]["gears"])
print("loads.gears 条目        :", len(p1["loads"]["gears"]), "→", len(p2["loads"]["gears"]))
print("safety_factors 位置数   :", p1["meta"]["safety_factor_count"], "→", p2["meta"]["safety_factor_count"])
print("  新增位置键            :", sorted(sf2 - sf1) or "（无）")
print("  丢失位置键            :", sorted(sf1 - sf2) or "（无）")

g1 = p1["results"].get("gear_info")
g2r = p2["results"].get("gear_info")
print("\nresults.gear_info       :", g1, "→", g2r)
print("results.torque_end      :", p1["results"].get("torque_end"), "→", p2["results"].get("torque_end"))
print("扭矩图 knots            :", p1["diagrams"]["torque"]["knots"], "→", p2["diagrams"]["torque"]["knots"])
print("扭矩图 markers 名称     :",
      [m.get("label") for m in p1["diagrams"]["torque"]["markers"]], "→",
      [m.get("label") for m in p2["diagrams"]["torque"]["markers"]])
print("弯矩图 markers 名称     :",
      [m.get("label") for m in p1["diagrams"]["bending"]["markers"]], "→",
      [m.get("label") for m in p2["diagrams"]["bending"]["markers"]])

def find(p, *path):
    cur = p
    for k in path:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(k)
    return cur

for key in ("Fr_DE_bearing", "Fr_NDE_bearing", "FrM_gear_force1", "FrM_gear_force2"):
    print("%-22s: %r → %r" % (key, find(p1, "results", key) or find(p1, "results", "bearing", key),
                              find(p2, "results", key)))

# 弯矩图数值是否随第二齿轮改变（线性叠加应当改变）
b1 = find(p1, "diagrams", "bending", "y_M_Fr_dense") or []
b2_ = find(p2, "diagrams", "bending", "y_M_Fr_dense") or []
same_len = len(b1) == len(b2_)
maxdiff = max((abs(a - c) for a, c in zip(b1, b2_)), default=None) if same_len else None
print("\n弯矩曲线长度            :", len(b1), "→", len(b2_), "| 最大差:", maxdiff)

t1 = find(p1, "diagrams", "torque", "y") or []
t2 = find(p2, "diagrams", "torque", "y") or []
tdiff = max((abs(a - c) for a, c in zip(t1, t2)), default=None) if len(t1) == len(t2) else None
print("扭矩曲线长度            :", len(t1), "→", len(t2), "| 最大差:", tdiff)
print("second gear in results.gears:", p2["loads"]["gears"])
print("keys of results:", [k for k in p2["results"].keys() if "gear" in k.lower() or "Fa" in k])
