# tests/api_smoke.py
"""
W1 验收：API 可独立调通 + 契约/错误体正确 + 与桌面版数值抽样一致

运行:
    cd <repo>/backend && ../../shaftcalc/venv/bin/python ../tests/api_smoke.py
（用后端 venv 运行 —— 它没有 PyQt5，顺带证明 API 运行时不依赖 Qt）
"""
import copy
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "backend"))

from scenarios import request_body_from_snapshot  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(f"  {'✅' if cond else '❌'} {name}" + ("" if cond else f"  {detail}"))
    if not cond:
        FAILS.append(name)


def val(snapshot_leaf):
    return float(snapshot_leaf["__float__"]) if isinstance(snapshot_leaf, dict) else snapshot_leaf


def main():
    client = TestClient(app)

    print("1. GET /api/health")
    r = client.get("/api/health")
    check("状态码 200", r.status_code == 200, str(r.status_code))
    h = r.json()
    check("ok=true 且带 version/pipeline", h.get("ok") is True and h.get("version") and h.get("pipeline"), str(h))

    print("2. GET /api/materials")
    r = client.get("/api/materials")
    mats = r.json()
    check("状态码 200 且材料数 ≥ 15", r.status_code == 200 and len(mats) >= 15, f"{r.status_code} / {len(mats)}")
    check("材料字段齐备", {"code", "sigma_B", "sigma_S", "sigma_zdW", "sigma_bW", "tau_tW"} <= set(mats[0]))

    print("3. POST /api/calculate —— S1 工况，与桌面版快照抽样比对")
    # 基准必须是**当前**桌面金标（__golden），不能是 __before（重构前的历史快照）：
    # 本测试的语义是"API 数值 == 桌面版数值"，用历史快照会在口径变更后误判
    # （2026-10-01 输入即中点：齿轮点载荷 216→242，6 个抽样键与 __before 不再相同）。
    body, snap = request_body_from_snapshot("snap/S1_single_gear_parallel_key__golden.json")
    r = client.post("/api/calculate", json=body)
    check("状态码 200", r.status_code == 200, f"{r.status_code} {r.text[:300]}")
    resp = r.json()
    check("ok=true", resp.get("ok") is True, str(resp)[:200])

    res = resp["results"]
    p = snap["params"]
    samples = {
        "total_length": "total_length",
        "gear_dm": "gear_dm",
        "o_gear_force": "o_gear_force",
        "gear_force_t": "gear_force_t",
        "gear_force_axial": "gear_force_axial",
        "Fr_DE_bearing": "Fr_DE_bearing",
        "Fr_NDE_bearing": "Fr_NDE_bearing",
        "torque_value": "torque_value",
        "Fr_xy_DE_total": "Fr_xy_DE_total",
        "Mxy_DE_bearing_mid": "Mxy_DE_bearing_mid",
    }
    for key in samples:
        want = val(p[key])
        got = res.get(key)
        check(f"{key} 逐位一致（{got!r}）", got == want, f"API={got!r} 桌面={want!r}")

    print("4. 安全系数（疲劳链）")
    sf = resp["safety_factors"]
    check("非空", len(sf) > 0, str(len(sf)))
    mine = sf.get("parallel_key_平键结束_2", {})
    desk = snap["safety_factors"].get("parallel_key_平键结束_2", {})
    if mine and desk:
        check("SF 一致", mine.get("SF") == val(desk["SF"]), f"API={mine.get('SF')!r} 桌面={val(desk['SF'])!r}")
        check("SB 一致", mine.get("SB") == val(desk["SB"]), f"API={mine.get('SB')!r} 桌面={val(desk['SB'])!r}")
    else:
        check("安全系数含平键位置", False, f"API keys={list(sf)[:4]} 桌面 keys={list(desk)[:4]}")

    print("5. 载荷列表回显（建议① 列表模型）")
    loads = resp["loads"]
    check("gears 1 个", len(loads["gears"]) == 1, str(loads["gears"])[:150])
    check("齿轮合力点已回填", loads["gears"][0].get("o_gear_force") == val(p["o_gear_force"]),
          str(loads["gears"][0].get("o_gear_force")))

    print("6. 错误契约（不使用『返回全零+弹窗』的旧模式）")
    bad = copy.deepcopy(body)
    bad["gears"][0]["z"] = 0
    r = client.post("/api/calculate", json=bad)
    check("字段级 422", r.status_code == 422 and r.json()["ok"] is False, f"{r.status_code} {r.text[:200]}")
    err = r.json()["errors"][0]
    check("含 field/code/message", {"field", "code", "message"} <= set(err), str(err))
    check("field 指向 gears.0.z", err["field"] == "gears.0.z", err["field"])

    bad2 = copy.deepcopy(body)
    bad2["bearings"]["NDE"]["position"] = bad2["bearings"]["DE"]["position"] - 10
    r = client.post("/api/calculate", json=bad2)
    check("业务规则 400", r.status_code == 400 and r.json()["ok"] is False, f"{r.status_code} {r.text[:200]}")
    check("业务错误信息可读", "DE轴承位置必须小于NDE轴承位置" in r.json()["errors"][0]["message"],
          r.json()["errors"][0]["message"])

    r = client.post("/api/calculate", json={"shaft": {}})
    check("缺字段 422 结构化", r.status_code == 422 and r.json()["ok"] is False, f"{r.status_code}")

    print("7. OpenAPI / Swagger 可访问")
    r = client.get("/openapi.json")
    paths = list(r.json()["paths"]) if r.status_code == 200 else []
    check("openapi.json 含三端点",
          {"/api/calculate", "/api/materials", "/api/health"} <= set(paths), str(paths))
    check("Swagger UI 可用", client.get("/docs").status_code == 200)

    print()
    if FAILS:
        print(f"❌ 失败 {len(FAILS)} 项: {FAILS}")
        return 1
    print("✅ W1 验收通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
