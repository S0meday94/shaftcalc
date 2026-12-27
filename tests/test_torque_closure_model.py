# tests/test_torque_closure_model.py
"""SC-011（P1-06）：多载荷/扭矩闭合的结构化说明 —— 门 46

清单要求把「多齿轮扭矩分配 / 输入输出角色 / 功率↔扭矩 / 扭矩闭环 / 端部扭矩 vs 意外不平衡」
从 warning 文本里解放出来，变成**结构化模型说明**。本轮新增（`meta` 下三项）：

  · `meta.torque_model`：
      shape（classic / multi_element）、elements[{name,kind,position,role,merged,
      torque_share_Nm}]、source_torque_Nm、residual_Nm、closed、mode、assumption、
      sink_count、sink_total_Nm、torque_share_Nm、end_torque_from_shaft_end、overlap；
  · `meta.power_torque`：shaft_power_kW / speed_rpm / torque_value_Nm /
      torque_from_power_Nm（9550·P/n）/ rel_diff / ok；
  · `meta.sign_convention`：radial/axial/moment/torque/fixing 的符号口径。

本门断言「结构化说明 == 实际计算」：roles 与元素数、share 与 sink_total、closed 与
residual、power_torque 与手算 9550·P/n 全部对得上；并在**同一门内验证反向一致性** ——
closed=False 必须有 TORQUE_NOT_CLOSED 的 ERROR 诊断，closed=True 则不许有。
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

from scenarios import SCENARIOS, request_body_from_snapshot  # noqa: E402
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

    # ================================================================
    # 1. 6 个金标工况：torque_model 结构完整、closed 与 residual 自洽
    # ================================================================
    for scen in SCENARIOS:
        b, _ = request_body_from_snapshot(os.path.join("snap", f"{scen}__golden.json"))
        j = post(client, b).json()
        meta = j.get("meta") or {}
        tm = meta.get("torque_model") or {}
        ok(bool(tm), f"{scen}: meta.torque_model 存在")
        ok(tm.get("shape") in ("classic", "multi_element"), f"{scen}: shape 合法", tm.get("shape"))
        els = tm.get("elements") or []
        ok(len(els) >= 1, f"{scen}: elements 非空", len(els))
        ok(all(e.get("role") in ("input", "output", "unspecified") for e in els),
           f"{scen}: 每个元素 role 合法", [e.get("role") for e in els])
        ok(all(e.get("name") for e in els), f"{scen}: 每个元素有 name", [e.get("name") for e in els])
        src = float(tm.get("source_torque_Nm") or 0.0)
        res = float(tm.get("residual_Nm") or 0.0)
        ok(src > 0, f"{scen}: source_torque_Nm > 0", src)
        ok(tm.get("closed") is (abs(res) <= 1e-9 * max(1.0, abs(src))),
           f"{scen}: closed 与 residual 自洽", (tm.get("closed"), res, src))
        ok(abs(res) < 1e-6, f"{scen}: 金标工况扭矩闭环（残差 0）", res)
        ok(isinstance(tm.get("assumption"), str) and tm.get("assumption"),
           f"{scen}: assumption 非空", tm.get("assumption"))
        ok("end_torque_from_shaft_end" in tm and "overlap" in tm,
           f"{scen}: 保留端部扭矩/重叠标志", sorted(tm)[:5])
        # 反向一致性：closed 与 TORQUE_NOT_CLOSED 诊断必须一致
        errs = [d.get("code") for d in (j.get("diagnostics") or [])
                if d.get("severity") == "ERROR"]
        if tm.get("closed"):
            ok("TORQUE_NOT_CLOSED" not in errs,
               f"{scen}: closed=True 时不得有 TORQUE_NOT_CLOSED 错误", errs[:4])
        else:
            ok("TORQUE_NOT_CLOSED" in errs,
               f"{scen}: closed=False 时必须有 TORQUE_NOT_CLOSED 错误", errs[:4])
        # 经典形状的角色语义：不区分输入/输出，且 assumption 明说
        if tm.get("shape") == "classic":
            ok(all(e["role"] == "unspecified" for e in els),
               f"{scen}: classic 形状 role=unspecified", [e["role"] for e in els])
            ok("经典" in tm.get("assumption", ""), f"{scen}: assumption 说明经典口径")

    # ================================================================
    # 2. power ↔ torque：与手算 9550·P/n 对拍
    # ================================================================
    b = body()
    j = post(client, b).json()
    pt = (j.get("meta") or {}).get("power_torque") or {}
    p_kw = float(b["shaft"]["power_kW"])
    n_rpm = float(b["shaft"]["speed_rpm"])
    t_exp = 9550.0 * p_kw / n_rpm
    ok(abs(float(pt.get("torque_from_power_Nm") or 0.0) - t_exp) <= 1e-9 * t_exp,
       "torque_from_power_Nm == 9550·P/n（手算对拍）", (pt.get("torque_from_power_Nm"), t_exp))
    ok(abs(float(pt.get("torque_value_Nm") or 0.0) - float(j["results"]["torque_value"])) < 1e-12,
       "torque_value_Nm == results.torque_value", (pt.get("torque_value_Nm"),
                                                  j["results"]["torque_value"]))
    rel = pt.get("rel_diff")
    ok(pt.get("ok") is True and rel is not None and float(rel) <= 1e-3,
       "power_torque.ok=True 且相对差 ≤ 1e-3（9550 常数口径）", (pt.get("ok"), rel))
    ok(abs(float(pt.get("shaft_power_kW") or 0.0) - p_kw) < 1e-12
       and abs(float(pt.get("speed_rpm") or 0.0) - n_rpm) < 1e-12,
       "power_torque 回显输入功率/转速", (pt.get("shaft_power_kW"), pt.get("speed_rpm")))

    # 无键（扭矩=0）→ power_torque 必须判不通过（0 ≠ 1333.8）
    b0 = body()
    b0["notch"] = {}
    j0 = post(client, b0).json()
    pt0 = (j0.get("meta") or {}).get("power_torque") or {}
    ok(pt0.get("ok") is False and float(pt0.get("torque_value_Nm") or 0.0) == 0.0,
       "无键（扭矩 0）→ power_torque.ok=False（0 与 9550·P/n 不符）", (pt0.get("ok"), pt0.get("torque_value_Nm")))

    # ================================================================
    # 3. 多输出元件：等分假设 + share 与 sink_total 一致
    # ================================================================
    b2 = body()
    g2 = dict(b2["gears"][0])
    g2["name"] = "齿轮2"
    g2["position"] = 200.0
    b2["gears"] = [dict(b2["gears"][0], power_kW=5.0), dict(g2, power_kW=5.0)]
    j2 = post(client, b2).json()
    tm2 = (j2.get("meta") or {}).get("torque_model") or {}
    ok(tm2.get("shape") == "multi_element", "两齿轮 → shape=multi_element", tm2.get("shape"))
    ok(tm2.get("mode") == "equal", "两输出且未给各自功率 → mode=equal", tm2.get("mode"))
    sinks2 = [e for e in (tm2.get("elements") or []) if e.get("role") == "output"]
    ins2 = [e for e in (tm2.get("elements") or []) if e.get("role") == "input"]
    ok(len(sinks2) == tm2.get("sink_count") >= 2, "输出元件数 == sink_count ≥ 2",
       (len(sinks2), tm2.get("sink_count")))
    ok(len(ins2) == 1, "闭合时恰好 1 个输入元件", len(ins2))
    share = tm2.get("torque_share_Nm")
    sink_total = float(tm2.get("sink_total_Nm") or 0.0)
    ok(share is not None and abs(share - sink_total / len(sinks2)) < 1e-9,
       "torque_share_Nm == sink_total / sink_count", (share, sink_total, len(sinks2)))
    ok(all(e.get("torque_share_Nm") == share for e in sinks2),
       "每个输出元件都带同一个 share", [e.get("torque_share_Nm") for e in sinks2])
    ok(abs(share * len(sinks2) - sink_total) < 1e-6, "Σshare == sink_total（分配守恒）",
       (share * len(sinks2), sink_total))
    ok("等分" in (tm2.get("assumption") or ""), "assumption 写明等分", tm2.get("assumption"))

    # ================================================================
    # 4. 符号约定随响应返回，并与 OpenAPI 文档一致
    # ================================================================
    sc = (j.get("meta") or {}).get("sign_convention") or {}
    for k in ("radial", "axial", "moment", "torque", "fixing"):
        ok(isinstance(sc.get(k), str) and len(sc.get(k, "")) >= 8,
           f"sign_convention.{k} 有内容", sc.get(k))
    spec = client.get("/openapi.json").json()
    sch = (spec.get("components", {}).get("schemas", {}).get("ExtLoadInput") or {}).get("properties") or {}
    mag_desc = (sch.get("magnitude") or {}).get("description") or ""
    ok("N" in mag_desc and ("N·m" in mag_desc or "N.m" in mag_desc) and "单位" in mag_desc,
       "OpenAPI：ExtLoadInput.magnitude 写明单位（N / N·m）", mag_desc[:120])
    ok(("径向" in (sc.get("radial") or "")) and ("轴向" in (sc.get("axial") or "")),
       "sign_convention 中文口径可读", sc.get("radial"))

    print(f"\n[多载荷/扭矩闭合模型] 检查 {checks} 条 · 失败 {fail} 条")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
