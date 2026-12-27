# tests/test_w2_selfcheck.py
"""
W2 反向对照（变异测试）：证明 api_regression 的比对器**抓得住错误**

一个只会输出 ✅ 的回归工具是不可信的。本脚本往"真实 API 响应"里注入各类
故障，逐一断言比对器必须报错 —— 其中数值类故障只改动 **1 个 ULP**
（math.nextafter），以此证明验收口径是"逐位一致"而不是"带容差的近似一致"。

运行（后端 venv，无 PyQt5）:
    cd backend && ../../shaftcalc/venv/bin/python ../tests/test_w2_selfcheck.py
"""
import contextlib
import copy
import io
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "backend"))

from api_regression import compare, flatten, normalize  # noqa: E402
from scenarios import request_body_from_snapshot  # noqa: E402

SCEN = "S1_single_gear_parallel_key"
SNAP = os.path.join(HERE, "snap", f"{SCEN}__golden.json")
FAILS, N_MUT = [], 0


def check(name, cond, detail=""):
    print(f"  {'✅' if cond else '❌'} {name}" + ("" if cond else f"  {detail}"))
    if not cond:
        FAILS.append(name)


def _quiet_compare(desk, api):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        ok, _ = compare(desk, api)
    return ok, buf.getvalue()


def expect_pass(name, desk, api):
    ok, out = _quiet_compare(desk, api)
    check(name, ok, "比对器却报差异：\n" + out[:400])


def expect_caught(name, desk, api):
    """注入故障 → 断言被抓到（同时打印比对器定位到的那一行作为证据）。"""
    global N_MUT
    N_MUT += 1
    ok, out = _quiet_compare(desk, api)
    evidence = ""
    if not ok:
        evidence = next((ln.strip() for ln in out.splitlines()
                         if ("缺 " in ln or "+" in ln or ":" in ln) and "比对路径" not in ln),
                        "（比对器报差异）")
    check(name, not ok, "❌ 没抓到！比对器输出：\n" + out[:400])
    if not ok and evidence:
        print(f"       定位: {evidence[:120]}")


def main():
    snap = json.load(open(SNAP, encoding="utf-8"))   # 金标 = 修正后的桌面行为
    body, _ = request_body_from_snapshot(SNAP)

    from fastapi.testclient import TestClient
    from app.main import app
    client = TestClient(app)
    with contextlib.redirect_stdout(io.StringIO()):
        resp = client.post("/api/calculate", json=body)
    check("取到基准响应", resp.status_code == 200 and resp.json().get("ok"),
          f"{resp.status_code}")
    payload = resp.json()

    desk_params = flatten(normalize(snap["params"]))
    desk_safety = flatten(normalize(snap["safety_factors"]))
    api_params = flatten(normalize(payload["results"]))
    api_safety = flatten(normalize(payload["safety_factors"]))

    print("\n【0. 未变异必须判通过（否则说明比对器恒报错）】")
    expect_pass("基准（无变异）判为逐位一致", desk_params, api_params)
    expect_pass("安全系数（无变异）判为逐位一致", desk_safety, api_safety)

    print("\n【注入故障 → 必须被抓到】")

    key = "Fr_DE_bearing"
    check(f"基准含待变异键 {key}", key in api_params and api_safety and api_params[key])
    before = api_params[key]
    mut = copy.deepcopy(api_params)
    mut[key] = math.nextafter(before, math.inf)
    expect_caught(f"① 主结果 {key} 改动 1 ULP（{before!r} → {mut[key]!r}）", desk_params, mut)

    sf_key = next(k for k in api_safety
                  if k.endswith(".SF") and isinstance(api_safety[k], float))
    before = api_safety[sf_key]
    mut = copy.deepcopy(api_safety)
    mut[sf_key] = math.nextafter(before, math.inf)
    expect_caught(f"② 安全系数 {sf_key} 改动 1 ULP", desk_safety, mut)

    mut = copy.deepcopy(api_params)
    del mut["total_length"]
    expect_caught("③ 主结果整键缺失（total_length）", desk_params, mut)

    d = [normalize(x) if isinstance(x, str) else x for x in snap["torque_func_samples"]]
    a = [normalize(x) for x in payload["results"]["torque_samples"]["y"]]
    a[57] = math.nextafter(a[57], math.inf)
    expect_caught("④ 扭矩曲线第 57 点改动 1 ULP（列表比对）", {"y": d}, {"y": a})

    mut = copy.deepcopy(api_safety)
    mut["undercut_1.SF"] = None            # ← 原缺陷形态：inf 被静默变 null
    expect_caught("⑤ inf 退化成 null（本轮修掉的那个缺陷形态）", desk_safety, mut)

    alt = os.path.join(HERE, "snap", f"{SCEN}__golden.json")
    desk_loads = flatten(normalize(json.load(open(alt, encoding="utf-8"))["params"]["gears"]),
                         "gears")
    api_loads = flatten(normalize(payload["loads"]["gears"]), "gears")
    check("基准载荷列表非空", len(desk_loads) > 0 and len(api_loads) > 0)
    expect_pass("载荷列表（无变异）判为逐位一致", desk_loads, api_loads)
    nk = next(k for k in api_loads if k.endswith(".name"))
    mut = copy.deepcopy(api_loads)
    mut[nk] = "改个名字"
    expect_caught(f"⑥ 载荷 {nk} 名字被改（W2 实际抓到过这类差异）", desk_loads, mut)

    mut = copy.deepcopy(api_params)
    mut["某个没登记过的新字段"] = 123.0
    expect_caught("⑦ 凭空冒出的未登记新键（不会被静默放过）", desk_params, mut)

    mut = copy.deepcopy(api_params)
    mut["总长"] = mut.pop("total_length")     # 键名改名
    expect_caught("⑧ 键被改名（total_length → 总长）", desk_params, mut)

    print()
    if FAILS:
        print(f"❌ 自检失败 {len(FAILS)} 项: {FAILS}")
        return 1
    print(f"✅ 自检通过：{N_MUT} 类注入故障全部被抓到"
          f"（数值类均为 1 ULP 级 → 验收口径确为『逐位一致』）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
