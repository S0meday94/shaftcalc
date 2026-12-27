# tests/test_position_validation.py
"""P0 入口位置校验（2026-12-27，门 32）

两条 P0：
  P0-1 轴承、齿轮、外载统一位置校验 —— 非法位置不得生成"正常计算结果"（400 + 字段定位）；
  P0-2 径向力 / 弯矩条件必填 —— 缺少作用点直接 422（只有轴向力可以不给位置）。

改动前实测（全部 200 / ok=true）：
  NDE 轴承 999（轴长 400）→ 200；齿轮中点 999 / 齿轮体出轴 → 200 + 重复 warning；
  径向力缺 position → 200 + warning「支反力计算失败: '<=' not supported...」；
  弯矩缺 position → 200 且**零告警**（位置被落成 0）；外载作用点 999 / -5 → 200。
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
        r = client.post("/api/calculate", json=body)
    return r.status_code, r.json()


def main():
    client = TestClient(app)
    base, _ = request_body_from_snapshot(SNAP)

    def body():
        return json.loads(json.dumps(base))

    def fields(j):
        return [e.get("field") for e in (j.get("errors") or [])]

    def msgs(j):
        return " ".join(e.get("message", "") for e in (j.get("errors") or []))

    # ---------- 0. 基准合法请求 ----------
    st, j = post(client, body())
    ok(st == 200 and j.get("ok") is True, "S1 基准请求 200", st)

    # ================================================================
    # P0-1 轴承位置
    # ================================================================
    b = body(); b["bearings"]["NDE"]["position"] = 999.0
    st, j = post(client, b)
    ok(st == 400 and j.get("ok") is False, "NDE 轴承 999（>轴长）→ 400", (st, str(j)[:120]))
    ok("bearings.NDE.position" in fields(j), "NDE 越界 → field=bearings.NDE.position", fields(j))
    ok("超出轴范围" in msgs(j), "NDE 越界文案说明轴范围", msgs(j)[:100])

    b = body(); b["bearings"]["DE"]["position"] = -20.0
    st, j = post(client, b)
    ok(st == 400, "DE 轴承 -20（负位置）→ 400", (st, str(j)[:120]))
    ok("bearings.DE.position" in fields(j), "DE 越界 → field=bearings.DE.position", fields(j))

    b = body(); b["bearings"]["DE"]["position"] = 450.0; b["bearings"]["NDE"]["position"] = 460.0
    st, j = post(client, b)
    ok(st == 400 and len([f for f in fields(j) if f.startswith("bearings.")]) == 2,
       "DE/NDE 同时越界 → 400 一次报两条", (st, fields(j)))

    b = body(); b["bearings"]["NDE"]["position"] = b["bearings"]["DE"]["position"] - 10
    st, j = post(client, b)
    ok(st == 400 and "DE轴承位置必须小于NDE轴承位置" in msgs(j),
       "DE ≥ NDE 仍走原业务规则文案（api_smoke 约定）", (st, msgs(j)[:80]))

    # ================================================================
    # P0-1 齿轮位置 / 齿轮体
    # ================================================================
    b = body(); b["gears"][0]["position"] = 999.0
    st, j = post(client, b)
    ok(st == 400 and "gears.0.position" in fields(j),
       "齿轮中点 999 → 400 field=gears.0.position", (st, fields(j)))
    ok("超出轴范围" in msgs(j), "齿轮越界文案说明轴范围", msgs(j)[:120])

    b = body(); b["gears"][0]["position"] = 5.0     # b=52 → 齿轮体 [-21, 31]
    st, j = post(client, b)
    ok(st == 400 and "gears.0.position" in fields(j),
       "齿轮中点 5（齿轮体 [-21,31] 出轴）→ 400", (st, fields(j)))
    ok("齿宽区间" in msgs(j) and "[-21.00, 31.00]" in msgs(j),
       "齿轮体越界文案给出 [中点∓b/2] 区间", msgs(j)[:140])

    # 合法边界：齿轮体右端面 == 轴端（374 + 26 = 400）必须放行
    b = body(); b["gears"][0]["position"] = 374.0
    st, j = post(client, b)
    ok(st == 200 and j.get("ok") is True, "齿轮贴右端（体=[348,400]）仍合法 → 200", st)

    # 第二只齿轮越界 → 指向 gears.1
    b = body(); g2 = dict(b["gears"][0]); g2["name"] = "齿轮2"; g2["position"] = 600.0
    b["gears"] = b["gears"] + [g2]
    st, j = post(client, b)
    ok(st == 400 and "gears.1.position" in fields(j),
       "第二只齿轮越界 → field=gears.1.position", (st, fields(j)))

    # ================================================================
    # P0-2 径向力 / 弯矩 条件必填（422）
    # ================================================================
    for label, load, want in (
        ("径向力缺 position", {"type": "radial", "magnitude": 1000.0}, "径向力"),
        ("径向力 position=null", {"type": "radial", "position": None, "magnitude": 1000.0}, "径向力"),
        ("弯矩缺 position", {"type": "moment", "magnitude": 100.0}, "弯矩"),
        ("径向力 position 空串（前端清空输入框）", {"type": "radial", "position": "", "magnitude": 1000.0}, "径向力"),
    ):
        b = body(); b["ext_loads"] = [load]
        st, j = post(client, b)
        ok(st == 422 and j.get("ok") is False, f"{label} → 422", (st, str(j)[:120]))
        ok("ext_loads.0" in fields(j), f"{label} → field 定位 ext_loads.0", fields(j))
        ok(want in msgs(j) and "position" in msgs(j),
           f"{label} → 文案点名 {want}/position", msgs(j)[:120])

    # 轴向力无需位置（合法，且给位置也行）
    b = body(); b["ext_loads"] = [{"type": "axial", "magnitude": 500.0}]
    st, j = post(client, b)
    ok(st == 200 and j.get("ok") is True, "轴向力不给 position 仍合法 → 200", st)

    # ================================================================
    # P0-1 外载作用点位置
    # ================================================================
    b = body(); b["ext_loads"] = [{"type": "radial", "position": 999.0, "magnitude": 1000.0}]
    st, j = post(client, b)
    ok(st == 400 and "ext_loads.0.position" in fields(j),
       "径向力作用点 999 → 400 field=ext_loads.0.position", (st, fields(j)))
    ok("超出轴范围" in msgs(j), "径向力越界文案说明轴范围", msgs(j)[:120])

    b = body(); b["ext_loads"] = [{"type": "moment", "position": -5.0, "magnitude": 100.0}]
    st, j = post(client, b)
    ok(st == 400 and "ext_loads.0.position" in fields(j),
       "弯矩作用点 -5 → 400 field=ext_loads.0.position", (st, fields(j)))

    b = body(); b["ext_loads"] = [{"type": "moment", "position": 200.0, "magnitude": 100.0}]
    st, j = post(client, b)
    ok(st == 400 and "ext_loads.0.position" in fields(j)
       and "外部弯矩作用点位置必须小于DE轴承受力点位置" in msgs(j),
       "弯矩作用点 ≥ DE 轴承 → 400 同一业务规则文案 + 字段定位", (st, msgs(j)[:100]))

    # 合法外载仍在原位可算（S2 口径：radial@80 / moment@40）
    b = body()
    b["ext_loads"] = [{"type": "radial", "position": 80.0, "magnitude": 1500.0},
                      {"type": "axial", "magnitude": 800.0},
                      {"type": "moment", "position": 40.0, "magnitude": 120.0}]
    st, j = post(client, b)
    ok(st == 200 and j.get("ok") is True, "合法外载（80 / 无位置轴向 / 40）→ 200", (st, str(j)[:120]))

    # ---------- 多类违规同时出现：一次报全 ----------
    b = body()
    b["bearings"]["NDE"]["position"] = 999.0
    b["gears"][0]["position"] = 999.0
    b["ext_loads"] = [{"type": "radial", "position": 999.0, "magnitude": 1000.0}]
    st, j = post(client, b)
    fs = set(fields(j))
    ok(st == 400 and {"bearings.NDE.position", "gears.0.position", "ext_loads.0.position"} <= fs,
       "轴承/齿轮/外载同时越界 → 400 一次报全三类", (st, sorted(fs)))

    # ---------- "非法位置不得生成正常结果" 总闸 ----------
    # 负面清单：任何一条都不允许再出现 200 + ok=true
    bad_cases = []
    b = body(); b["bearings"]["NDE"]["position"] = 999.0; bad_cases.append(("brearing999", b))
    b = body(); b["gears"][0]["position"] = 5.0; bad_cases.append(("gearband", b))
    b = body(); b["ext_loads"] = [{"type": "radial", "magnitude": 1000.0}]; bad_cases.append(("radial-nopos", b))
    b = body(); b["ext_loads"] = [{"type": "moment", "magnitude": 100.0}]; bad_cases.append(("moment-nopos", b))
    for name, bb in bad_cases:
        st, j = post(client, bb)
        ok(st in (400, 422) and j.get("ok") is False,
           f"[负面清单] {name} 不得返回 200/ok=true", (st, j.get("ok")))

    print(f"\n[入口位置校验 P0] 检查 {checks} 条 · 失败 {fail} 条")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
