# tests/test_gear_validation.py
"""P0-03 / SC-003：齿轮参数范围校验（螺旋角 / 功率）—— 门 38

改动前：GearInput.beta_n 无任何范围限制 —— 负角度、90°（cos→0 除零）、大角度都能进计算；
power_kW 也没有正值约束（0 或负值被当成"该齿轮输出 0/负功率"）。

改动后：
  · beta_n ∈ [0, 45]（deg），**非负**：旋向由 hand 表示，避免"符号 + 旋向"重复表达方向；
    0 = 直齿；
  · power_kW 可选，但给了就必须 > 0（空串视同未填，兼容前端清空输入框/旧草稿）；
  · 各齿轮给定功率之和 > 轴输入功率 → WARNING 诊断（不阻断，因模型中功率无符号、
    多齿轮轴上可能有输入齿轮）；
  · 不支持的参数组合（超范围 β / α / 功率）直接 422，字段级定位。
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

from scenarios import request_body_from_snapshot  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402

SNAP = os.path.join(HERE, "snap", "S1_single_gear_parallel_key__golden.json")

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
        return client.post("/api/calculate", json=body)


def main():
    client = TestClient(app)
    base, _ = request_body_from_snapshot(SNAP)

    def body():
        return json.loads(json.dumps(base))

    def fields(j):
        return [e.get("field") for e in (j.get("errors") or [])]

    def msgs(j):
        return " ".join(e.get("message", "") for e in (j.get("errors") or []))

    # ---------- 1. 螺旋角合法档位 ----------
    for beta in (0.0, 15.0, 30.0, 45.0):
        b = body(); b["gears"][0]["beta_n"] = beta
        r = post(client, b)
        j = r.json()
        ok(r.status_code == 200 and j.get("ok") is True,
           f"β_n={beta:g}° 合法 → 200", (r.status_code, str(j)[:120]))

    # β=0（直齿）必须真的改变轴向力（真算进去了，不是被忽略）
    b0 = body(); b0["gears"][0]["beta_n"] = 0.0
    r0 = post(client, b0)
    j0 = r0.json()
    res0 = j0.get("results") or {}
    ok(abs(float(res0.get("gear_force_axial", 0.0) or 0.0)) < 1e-9,
       "β_n=0（直齿）→ 齿轮轴向力为 0", res0.get("gear_force_axial"))

    # ---------- 2. 螺旋角非法档位 → 422 ----------
    for beta, why in ((-5.0, "负螺旋角"), (45.1, "略超上限"), (60.0, "大角度"),
                      (90.0, "90°（cos→0）"), (120.0, "超出数学/工程范围")):
        b = body(); b["gears"][0]["beta_n"] = beta
        r = post(client, b)
        j = r.json()
        ok(r.status_code == 422 and j.get("ok") is False,
           f"{why} β_n={beta:g}° → 422", (r.status_code, str(j)[:100]))
        ok("gears.0.beta_n" in fields(j),
           f"{why} β_n={beta:g}° → field=gears.0.beta_n", fields(j))

    # 第二只齿轮越界 → 字段定位 gears.1.beta_n
    b = body(); g2 = dict(b["gears"][0]); g2["name"] = "齿轮2"; g2["position"] = 80.0
    g2["beta_n"] = 50.0; b["gears"] = b["gears"] + [g2]
    r = post(client, b)
    j = r.json()
    ok(r.status_code == 422 and "gears.1.beta_n" in fields(j),
       "第二只齿轮 β 越界 → field=gears.1.beta_n", (r.status_code, fields(j)))

    # ---------- 3. 齿轮功率 ----------
    for pw, should_ok, label in ((5.0, True, "正功率"), (None, True, "不填功率"),
                                 ("", True, "空串功率（视同未填）"),
                                 (0.0, False, "功率=0"), (-3.0, False, "负功率")):
        b = body(); b["gears"][0]["power_kW"] = pw
        r = post(client, b)
        j = r.json()
        if should_ok:
            ok(r.status_code == 200 and j.get("ok") is True,
               f"{label} → 200", (r.status_code, str(j)[:120]))
        else:
            ok(r.status_code == 422 and "gears.0.power_kW" in fields(j),
               f"{label} → 422 field=gears.0.power_kW", (r.status_code, fields(j)))

    # ---------- 4. 多齿轮功率之和 vs 轴输入功率（诊断，不阻断） ----------
    b = body()
    g2 = dict(b["gears"][0]); g2["name"] = "齿轮2"; g2["position"] = 80.0
    b["gears"] = [dict(b["gears"][0], power_kW=5.0), dict(g2, power_kW=5.0)]
    r = post(client, b)
    j = r.json()
    ok(r.status_code == 200, "两齿轮功率 5+5=10 > 7.5 仍可计算（不阻断）", r.status_code)
    w = " ".join(j.get("warnings") or [])
    ok("齿轮功率之和" in w and "15" not in w, "功率和超输入 → warning 写明", w[:120])
    ok("10" in w and "7.5" in w, "warning 给出 ΣP=10 与轴输入 7.5", w[:160])
    d = [x for x in (j.get("diagnostics") or []) if x.get("code") == "GEAR_POWER_SUM_EXCEEDS_SHAFT"]
    ok(len(d) == 1 and d[0].get("severity") == "WARNING" and d[0].get("stage") == "gear_params",
       "结构化诊断 GEAR_POWER_SUM_EXCEEDS_SHAFT / WARNING / gear_params",
       j.get("diagnostics"))
    ok(j.get("calculation_status") == "complete" and j.get("ok") is True,
       "功率和不一致只是 WARNING，不把结果降级成 partial",
       j.get("calculation_status"))

    # 和 ≤ 输入功率 → 不出现该提示
    b = body()
    g2 = dict(b["gears"][0]); g2["name"] = "齿轮2"; g2["position"] = 80.0
    b["gears"] = [dict(b["gears"][0], power_kW=4.0), dict(g2, power_kW=3.0)]
    r = post(client, b)
    j = r.json()
    ok("齿轮功率之和" not in " ".join(j.get("warnings") or []),
       "ΣP=7.0 ≤ 7.5 → 无功率和告警", (j.get("warnings") or [])[:2])

    # ---------- 5. 不支持的参数组合（既有约束也在） ----------
    b = body(); b["gears"][0]["alpha_n"] = 50.0
    r = post(client, b)
    ok(r.status_code == 422 and "gears.0.alpha_n" in fields(r.json()),
       "α_n=50°（>45）仍 422", (r.status_code, fields(r.json())))

    # ---------- 6. 口径说明写在 OpenAPI 里（单位 deg / 非负 / 范围） ----------
    spec = client.get("/openapi.json").json()
    gs = (spec.get("components", {}).get("schemas", {}).get("GearInput") or {}).get("properties") or {}
    bd = (gs.get("beta_n") or {}).get("description") or ""
    ok("deg" in bd and "非负" in bd and "45" in bd,
       "OpenAPI 写明 beta_n 单位 deg / 非负 / 上限 45", bd[:120])
    ok("hand" in "".join(sorted(gs)) or "hand" in json.dumps(gs, ensure_ascii=False),
       "OpenAPI 保留 hand（旋向）字段 —— 方向不由 β 符号表达")

    print(f"\n[齿轮参数校验] 检查 {checks} 条 · 失败 {fail} 条")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
