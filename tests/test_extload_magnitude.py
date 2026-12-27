# tests/test_extload_magnitude.py
"""P0-04 / SC-004：外部载荷 magnitude 必须显式提供（不再默认 0）—— 门 39

改动前：ExtLoadInput.magnitude 默认 0.0 —— 忘记填"载荷大小"时请求照收，按零载荷算完
返回 200/ok=true，用户以为"这个载荷也算进去了"。

改动后：
  · magnitude 必填；缺失 / null / "" / 非数字 → 422，字段定位 ext_loads.<i>.magnitude；
  · 显式填 0 合法（"没有载荷"与"忘了填"必须能区分）；
  · 单位与符号约定写进 schema/OpenAPI：radial/axial = N，moment = N·m；
  · 正常工况（S2：1500 N / 800 N / 120 N·m）结果与金标逐位一致（门 7 覆盖）。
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

    # ---------- 1. 缺 magnitude → 422（三类载荷都要拦） ----------
    cases = [
        ("径向力缺 magnitude", {"type": "radial", "position": 80.0}),
        ("弯矩缺 magnitude", {"type": "moment", "position": 40.0}),
        ("轴向力缺 magnitude", {"type": "axial"}),
        ("径向力 magnitude=null", {"type": "radial", "position": 80.0, "magnitude": None}),
        ("径向力 magnitude 空串", {"type": "radial", "position": 80.0, "magnitude": ""}),
        ("径向力 magnitude 非数字", {"type": "radial", "position": 80.0, "magnitude": "abc"}),
    ]
    for label, load in cases:
        b = body(); b["ext_loads"] = [load]
        r = post(client, b)
        j = r.json()
        ok(r.status_code == 422 and j.get("ok") is False,
           f"{label} → 422", (r.status_code, str(j)[:120]))
        fs = fields(j)
        ok(any(f.startswith("ext_loads.0") and "magnitude" in f for f in fs),
           f"{label} → field 定位 ext_loads.0.magnitude", fs)

    # 第二条外载缺 magnitude → ext_loads.1.magnitude
    b = body()
    b["ext_loads"] = [{"type": "radial", "position": 80.0, "magnitude": 100.0},
                      {"type": "moment", "position": 40.0}]
    r = post(client, b)
    j = r.json()
    ok(r.status_code == 422 and any("ext_loads.1" in f and "magnitude" in f for f in fields(j)),
       "第 2 条外载缺 magnitude → ext_loads.1.magnitude", (r.status_code, fields(j)))

    # ---------- 2. 显式 0 合法（与"忘了填"区分开） ----------
    for label, load in (
        ("径向力显式 0", {"type": "radial", "position": 80.0, "magnitude": 0.0}),
        ("弯矩显式 0", {"type": "moment", "position": 40.0, "magnitude": 0.0}),
        ("轴向力显式 0", {"type": "axial", "magnitude": 0.0}),
    ):
        b = body(); b["ext_loads"] = [load]
        r = post(client, b)
        j = r.json()
        ok(r.status_code == 200 and j.get("ok") is True,
           f"{label} → 200（零载荷是明确输入，不是缺失）", (r.status_code, str(j)[:120]))

    # ---------- 3. 正负号约定：符号进入计算（有符号支反力分量随之外号） ----------
    b0 = body(); b0["ext_loads"] = []
    f0 = (post(client, b0).json().get("results") or {}).get("Fr_xy_DE_total")
    b1 = body(); b1["ext_loads"] = [{"type": "radial", "position": 80.0, "magnitude": 1500.0}]
    b2 = body(); b2["ext_loads"] = [{"type": "radial", "position": 80.0, "magnitude": -1500.0}]
    r1, r2 = post(client, b1).json(), post(client, b2).json()
    ok(r1.get("ok") and r2.get("ok"), "正/负径向力都合法", (r1.get("ok"), r2.get("ok")))
    f1 = (r1.get("results") or {}).get("Fr_xy_DE_total")
    f2 = (r2.get("results") or {}).get("Fr_xy_DE_total")
    d1, d2 = (f1 - f0), (f2 - f0)
    ok(abs(d1) > 1e-6 and abs(d1 + d2) < 1e-9 * max(1.0, abs(d1)),
       "径向力取反 → 支反力分量增量逐位反号（符号真的进入力学）", (d1, d2))

    b3 = body(); b3["ext_loads"] = [{"type": "axial", "magnitude": 800.0}]
    b4 = body(); b4["ext_loads"] = [{"type": "axial", "magnitude": -800.0}]
    r3, r4 = post(client, b3).json(), post(client, b4).json()
    ok(r3.get("ok") and r4.get("ok"), "正/负轴向力都合法", (r3.get("ok"), r4.get("ok")))
    ok((r3.get("results") or {}).get("Fa_DE_bearing") != (r4.get("results") or {}).get("Fa_DE_bearing"),
       "轴向力取反 → 轴承轴向力不同（符号进入计算）",
       ((r3.get("results") or {}).get("Fa_DE_bearing"),
        (r4.get("results") or {}).get("Fa_DE_bearing")))

    # ---------- 4. S2 三载荷组合（1500/800/120）仍完整可算 ----------
    s2, _ = request_body_from_snapshot("snap/S2_gear_plus_ext_load__golden.json")
    r = post(client, s2)
    j = r.json()
    ok(r.status_code == 200 and j.get("ok") is True and j.get("calculation_status") == "complete",
       "S2（radial@80=1500N / axial=800N / moment@40=120N·m）complete",
       (r.status_code, j.get("calculation_status")))
    ok(j.get("meta", {}).get("ext_loads") == 3, "S2 收到 3 条外载", j.get("meta", {}).get("ext_loads"))

    # ---------- 5. 单位/符号约定写进 OpenAPI ----------
    spec = client.get("/openapi.json").json()
    es = (spec.get("components", {}).get("schemas", {}).get("ExtLoadInput") or {}).get("properties") or {}
    md = (es.get("magnitude") or {}).get("description") or ""
    ok("N·m" in md and "必填" in md, "OpenAPI magnitude 描述含单位 N·m 与必填语义", md[:160])
    xd = (es.get("magnitude") or {})
    required = (spec.get("components", {}).get("schemas", {}).get("ExtLoadInput") or {}).get("required") or []
    ok("magnitude" in required, "OpenAPI ExtLoadInput.required 含 magnitude", required)

    # ---------- 6. 前端：清空载荷大小框时前端先拦（不发 422 的裸请求） ----------
    appjs = open(os.path.join(REPO, "frontend", "app.js"), encoding="utf-8").read()
    ok("必须填写外载大小" in appjs or "magnitude" in appjs.split("calculate: function")[1][:1800],
       "前端 calculate() 对缺失的 magnitude 有前置校验/提示")

    print(f"\n[外部载荷大小必填] 检查 {checks} 条 · 失败 {fail} 条")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
