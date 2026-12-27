# tests/test_finite_input_validation.py
"""P0-01 / SC-001：全局禁止非法浮点输入（NaN / ±Infinity）—— 门 36

改动前实测：JSON 字面量 NaN / Infinity（Python json.loads 默认接受）能绕过范围判断
（NaN 的比较全为 False）一路流进计算核心，最终返回 200 / ok=true + 一串 NaN。
另外 legacy_params 是自由字典，Pydantic 不递归校验，同样是洞。

改动后：
  · 所有输入模型继承 FiniteInputModel（allow_inf_nan=False）→ 422 finite_number，字段级定位；
  · legacy_params 递归扫描（dict/list/float/字符串形态）→ 422，message 带具体路径；
  · 字符串 "NaN"/"Infinity" 同样拒绝；
  · 正常计算产生的 inf 安全系数（该截面零应力）仍按契约序列化成 "inf" 字符串，不误判。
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

SNAP = os.path.join(HERE, "snap", "S1_single_gear_parallel_key__golden.json")

fail = 0
checks = 0


def ok(cond, msg, extra=None):
    global fail, checks
    checks += 1
    if not cond:
        fail += 1
        print(f"  ❌ {msg}" + ("" if extra is None else f"  → {extra}"))


def post_raw(client, body, literal="NaN"):
    """序列化成 JSON 文本后，把占位字符串 "__NUM__" 换成裸 NaN/Infinity 字面量发送。

    （httpx 的 json= 会走 json.dumps；这里直接用 content= 保证浏览器/前端能造的
    非法 JSON 字面量真的送进服务端。）
    """
    txt = json.dumps(body).replace('"__NUM__"', literal)
    with contextlib.redirect_stdout(io.StringIO()):
        return client.post("/api/calculate", content=txt.encode("utf-8"),
                           headers={"Content-Type": "application/json"})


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

    # ---------- 0. 基准正常请求 ----------
    r = post(client, body())
    j = r.json()
    ok(r.status_code == 200 and j.get("ok") is True, "S1 基准请求 200/ok", r.status_code)

    # ---------- 1. JSON 字面量 NaN / ±Infinity（结构化字段） ----------
    cases = []

    b = body(); b["bearings"]["DE"]["position"] = "__NUM__"
    cases.append(("轴承 position=NaN", b, "NaN", "bearings.DE.position"))
    b = body(); b["gears"][0]["position"] = "__NUM__"
    cases.append(("齿轮 position=Infinity", b, "Infinity", "gears.0.position"))
    b = body(); b["ext_loads"] = [{"type": "radial", "position": 80.0, "magnitude": "__NUM__"}]
    cases.append(("外载 magnitude=NaN", b, "NaN", "ext_loads.0.magnitude"))
    b = body(); b["shaft"]["segments"][0]["diameter"] = "__NUM__"
    cases.append(("轴径 diameter=-Infinity", b, "-Infinity", "shaft.segments.0.diameter"))
    b = body(); b["shaft"]["power_kW"] = "__NUM__"
    cases.append(("功率 power_kW=Infinity", b, "Infinity", "shaft.power_kW"))
    b = body(); b["notch"]["parallel_key_pos"] = "__NUM__"
    cases.append(("缺口 parallel_key_pos=NaN", b, "NaN", "notch.parallel_key_pos"))

    for label, bb, lit, want_field in cases:
        r = post_raw(client, bb, lit)
        jj = r.json()
        ok(r.status_code == 422 and jj.get("ok") is False,
           f"{label} → 422", (r.status_code, str(jj)[:120]))
        ok(want_field in fields(jj), f"{label} → field={want_field}", fields(jj))
        ok(jj.get("errors") and jj["errors"][0].get("code") == "finite_number",
           f"{label} → code=finite_number", (jj.get("errors") or [{}])[0].get("code"))

    # ---------- 2. 字符串形态 "NaN"/"Infinity"（前端绕过校验的另一条路） ----------
    for bad_str in ("NaN", "Infinity", "-Infinity", "inf", "nan"):
        b = body(); b["bearings"]["NDE"]["position"] = bad_str
        r = post(client, b)
        jj = r.json()
        ok(r.status_code == 422 and "bearings.NDE.position" in fields(jj),
           f'字符串 "{bad_str}" 也不得进入计算 → 422', (r.status_code, str(jj)[:100]))

    # ---------- 3. legacy_params 递归检查 ----------
    b = body(); b["legacy_params"] = {"Load_power": "__NUM__"}
    r = post_raw(client, b, "NaN")
    jj = r.json()
    ok(r.status_code == 422 and jj.get("ok") is False, "legacy_params 顶层 NaN → 422", r.status_code)
    ok("legacy_params" in msgs(jj) and "Load_power" in msgs(jj),
       "legacy_params 报错点名路径 Load_power", msgs(jj)[:140])

    # 嵌套 list / dict
    b = body(); b["legacy_params"] = {"gears": [{"power": "__NUM__"}]}
    r = post_raw(client, b, "Infinity")
    jj = r.json()
    ok(r.status_code == 422 and "legacy_params.gears[0].power" in msgs(jj),
       "legacy_params 嵌套 list/dict 里的 Infinity → 422 并给出路径",
       (r.status_code, msgs(jj)[:140]))

    b = body(); b["legacy_params"] = {"a": {"b": ["x", "__NUM__"]}}
    r = post_raw(client, b, "-Infinity")
    jj = r.json()
    ok(r.status_code == 422 and "legacy_params.a.b[1]" in msgs(jj),
       "legacy_params 深层嵌套 -Infinity → 422 并给出路径", (r.status_code, msgs(jj)[:140]))

    # 字符串形态
    b = body(); b["legacy_params"] = {"Load_rev": "NaN"}
    r = post(client, b)
    jj = r.json()
    ok(r.status_code == 422 and "legacy_params" in msgs(jj),
       'legacy_params 内字符串 "NaN" → 422', (r.status_code, msgs(jj)[:120]))

    # 合法 legacy_params（旧工程文件）仍可用
    b = body(); b["legacy_params"] = {"Load_power": 7.5, "some_note": "ok", "nested": {"x": 1}}
    r = post(client, b)
    ok(r.status_code == 200 and r.json().get("ok") is True,
       "legacy_params 正常数值不受影响 → 200", (r.status_code, str(r.json())[:120]))

    # ---------- 4. 负面清单：以上任何非法输入都不得返回 200/ok=true ----------
    bad_list = []
    b = body(); b["bearings"]["DE"]["position"] = "__NUM__"; bad_list.append(("NaN-bearing", b, "NaN"))
    b = body(); b["legacy_params"] = {"nested": ["__NUM__"]}; bad_list.append(("NaN-legacy", b, "NaN"))
    for name, bb, lit in bad_list:
        r = post_raw(client, bb, lit)
        jj = r.json()
        ok(r.status_code == 422 and jj.get("ok") is False,
           f"[负面清单] {name} 不得 200/ok=true", (r.status_code, jj.get("ok")))

    # ---------- 5. 区分"输入非法"与"计算产生的 inf" ----------
    # S1 的 undercut_1 / undercut_3 应力为零 → SF 合法地是 inf，必须保留为字符串 "inf"。
    r = post(client, body())
    jj = r.json()
    sf = jj.get("safety_factors") or {}
    inf_vals = [v.get("SF") for v in sf.values() if isinstance(v, dict)]
    ok(r.status_code == 200 and jj.get("calculation_status") == "complete",
       "基准请求 complete（inf 安全系数不被当成输入错误）", jj.get("calculation_status"))
    ok("inf" in inf_vals, '计算产生的无穷安全系数按契约写成字符串 "inf"', inf_vals)

    # plain() 口径直接单测（inf / -inf / nan → 字符串；普通值原样）
    sys.path.insert(0, REPO)
    from services.serialize import plain  # noqa: E402
    ok(plain(float("inf")) == "inf" and plain(float("-inf")) == "-inf"
       and plain(float("nan")) == "nan" and plain(1.5) == 1.5,
       "services.serialize.plain：非有限 → 字符串，有限值原样")

    # 文档口径：JSON 无 NaN/Infinity，输出侧统一字符串
    ok(math.isinf(float("inf")), "(自证) float('inf') 可被 float 解析用于往返测试")

    print(f"\n[有限浮点输入校验] 检查 {checks} 条 · 失败 {fail} 条")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
