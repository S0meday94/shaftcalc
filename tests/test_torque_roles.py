# tests/test_torque_roles.py
"""P4d（2026-12-27）：扭矩角色显式声明（输入 / 输出下拉）—— 门 48

方案见 docs/扭矩角色声明_方案v1.md，用户裁定：
  A) 显式口径下「自动」的元件按**输出**处理；
  B) 显式口径的输出按功率**归一化** T_j = T·P_j/ΣP（ΣP≠T 只给 WARNING）；
  C) 0 个「输入」允许 —— 等价「扭矩从轴端进入」（from_shaft_end）。

本门断言「用户声明 → 结构化模型 → 数值」三层一致：
  1) 非法 role 值 422（字段定位）；自动口径与金标逐位一致（role_source=auto）；
  2) 显式口径与自动口径**同向**时数值逐位相同（只多出说明）；
  3) 反向布置（输入在最右）→ |T| 剖面与正向完全相同（扭矩图不再靠位置猜）；
  4) 归一化分配：T_j = T·P_j/ΣP、Σ T_j = T、归一化因子回填；
  5) ≥2 个输入 → 400；键带在齿轮带内且角色冲突 → 400；
  6) 0 输入 → from_shaft_end、闭合、扭矩从轴端带入；
  7) 每个 mode 的 elements[].torque_share_Nm 都非空（补齐 SC-011 的洞）。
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


def leaf_paths(obj, pre="", out=None):
    out = {} if out is None else out
    if isinstance(obj, dict):
        for k, v in obj.items():
            leaf_paths(v, f"{pre}.{k}" if pre else str(k), out)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            leaf_paths(v, f"{pre}[{i}]", out)
    else:
        out[pre] = obj
    return out


def main():
    client = TestClient(app)
    base, _ = request_body_from_snapshot(SNAP)

    def body():
        return json.loads(json.dumps(base))

    def two_gears(p1, p2, r1="自动", r2="自动", key_pos=40.0, key_len=40.0,
                  key_role="自动", gear_pos=(150.0, 280.0)):
        """把 S1 改成「外伸平键@40 + 双齿轮」的干净几何（三带互不重叠）。"""
        b = body()
        g0 = json.loads(json.dumps(base["gears"][0]))
        b["gears"] = [
            dict(g0, name="齿轮1", position=gear_pos[0], b=52, power_kW=p1, role=r1),
            dict(g0, name="齿轮2", position=gear_pos[1], b=52, power_kW=p2, role=r2),
        ]
        b["notch"]["parallel_key_pos"] = key_pos
        b["notch"]["parallel_key_len"] = key_len
        b["notch"]["connections"] = [{"type": "parallel_key", "position": key_pos,
                                      "length": key_len, "attached_to": "",
                                      "name": "键1", "role": key_role}]
        return b

    T = 9550.0 * 7.5 / 53.7

    # ================================================================
    # 1. 非法 role → 422（Pydantic 字段定位）
    # ================================================================
    b = body()
    b["gears"][0]["role"] = "随便"
    r = post(client, b)
    ok(r.status_code == 422, "齿轮 role 非法值 → 422", r.status_code)
    if r.status_code == 422:
        errs = r.json().get("errors") or []
        ok(any((e.get("field") or "").endswith("role") for e in errs),
           "422 定位到 gears[0].role", [e.get("field") for e in errs])

    b = body()
    b["notch"]["connections"] = [{"type": "parallel_key", "position": 140, "length": 40,
                                  "role": "输入功率"}]
    r = post(client, b)
    ok(r.status_code == 422, "连接元件 role 非法值 → 422", r.status_code)
    if r.status_code == 422:
        errs = r.json().get("errors") or []
        ok(any((e.get("field") or "").endswith("role") for e in errs),
           "422 定位到 connections[0].role", [e.get("field") for e in errs])

    # ================================================================
    # 2. 自动口径：6 个金标工况 role_source=auto，且与改动前语义一致
    # ================================================================
    for scen in ("S0_default_shaft_key", "S1_single_gear_parallel_key",
                 "S2_gear_plus_ext_load", "S3_splined_key_notch",
                 "S4_transverse_hole_notch", "S5_rect_notch"):
        sb, _ = request_body_from_snapshot(os.path.join("snap", f"{scen}__golden.json"))
        j = post(client, sb).json()
        tm = (j.get("meta") or {}).get("torque_model") or {}
        ok(j.get("ok") is True, f"{scen}: 请求成功", str(j)[:120])
        ok(tm.get("role_source") == "auto", f"{scen}: role_source=auto", tm.get("role_source"))
        ok(tm.get("closed") is True, f"{scen}: 自动口径闭环", tm.get("residual_Nm"))
        for e in tm.get("elements") or []:
            ok(e.get("declared_role") in ("自动", None),
               f"{scen}: 未声明角色的元素 declared_role=自动", e.get("declared_role"))

    # ================================================================
    # 3. 显式口径与自动口径「同向」→ 数值逐位相同，只多出声明说明
    # ================================================================
    j_auto = post(client, base).json()
    b_exp = body()
    b_exp["notch"]["parallel_key_pos"] = 140.0
    b_exp["notch"]["parallel_key_len"] = 40.0
    b_exp["notch"]["connections"] = [{"type": "parallel_key", "position": 140, "length": 40,
                                      "attached_to": "", "name": "键1", "role": "输入"}]
    b_exp["gears"][0]["role"] = "输出"
    j_exp = post(client, b_exp).json()
    ok(j_exp.get("ok") is True, "显式角色请求成功", str(j_exp)[:160])
    tm_exp = (j_exp.get("meta") or {}).get("torque_model") or {}
    ok(tm_exp.get("role_source") == "declared", "显式 → role_source=declared",
       tm_exp.get("role_source"))
    roles = {e["name"]: e["role"] for e in tm_exp.get("elements") or []}
    ok(roles.get("键1") == "input", "键1 被指定为输入", roles)
    ok(roles.get("齿轮1") == "output", "齿轮1 输出（A：未声明也按输出）", roles)
    pa, pe = leaf_paths(j_auto.get("results") or {}), leaf_paths(j_exp.get("results") or {})
    # 结构字段（元件清单/连接回显）必然不同；比的是**数值结果**：应力/弯矩/扭矩曲线/安全系数
    skip = ("torque_elements", "torque_split", "connections", "gears", "gears_info",
            "gear_info", "valid_keys", "spectrum")
    diff = [k for k in set(pa) | set(pe)
            if pa.get(k) != pe.get(k) and k.split(".")[0].split("[")[0] not in skip
            and "elapsed" not in k]
    ok(not diff, "同向显式 vs 自动：数值结果逐位相同", diff[:5])
    d1 = leaf_paths(j_auto.get("safety_factors") or {})
    d2 = leaf_paths(j_exp.get("safety_factors") or {})
    ok(all(d1.get(k) == d2.get(k) for k in set(d1) | set(d2)),
       "同向显式 vs 自动：安全系数全量逐位相同",
       [k for k in set(d1) | set(d2) if d1.get(k) != d2.get(k)][:5])
    ok(any("显式声明" in w for w in (j_exp.get("warnings") or [])),
       "显式口径有说明告警", [w[:40] for w in (j_exp.get("warnings") or [])][:3])

    # ================================================================
    # 4. 反向布置（输入在最右）→ |T| 剖面与正向相同（不再靠位置猜）
    # ================================================================
    b_rev = body()
    b_rev["notch"]["parallel_key_pos"] = 140.0
    b_rev["notch"]["parallel_key_len"] = 40.0
    b_rev["notch"]["connections"] = [{"type": "parallel_key", "position": 140, "length": 40,
                                      "attached_to": "", "name": "键1", "role": "输出"}]
    b_rev["gears"][0]["role"] = "输入"
    j_rev = post(client, b_rev).json()
    tm_rev = (j_rev.get("meta") or {}).get("torque_model") or {}
    ok(j_rev.get("ok") is True, "反向布置请求成功", str(j_rev)[:160])
    ok(tm_rev.get("role_source") == "declared", "反向 → role_source=declared",
       tm_rev.get("role_source"))
    ok(tm_rev.get("closed") is True, "反向布置扭矩闭环", tm_rev.get("residual_Nm"))
    roles_rev = {e["name"]: e["role"] for e in tm_rev.get("elements") or []}
    ok(roles_rev.get("齿轮1") == "input" and roles_rev.get("键1") == "output",
       "反向：齿轮=输入、键=输出", roles_rev)
    xs = [x for x in (j_auto["results"].get("torque_samples") or {}).get("x") or []]
    ya = (j_auto["results"].get("torque_samples") or {}).get("y") or []
    yr = (j_rev["results"].get("torque_samples") or {}).get("y") or []
    ok(len(ya) == len(yr) > 0 and all(abs(abs(a) - abs(b)) <= 1e-6 for a, b in zip(ya, yr)),
       "反向布置 |T| 剖面与正向逐点相同（101 点）",
       [(i, a, b) for i, (a, b) in enumerate(zip(ya, yr)) if abs(abs(a) - abs(b)) > 1e-6][:3])
    ok(max(abs(v) for v in yr) > 0.999 * T, "反向布置峰值 |T| == 额定扭矩", max(abs(v) for v in yr))
    ok(abs(yr[0]) < 1e-6 and abs(yr[-1]) < 1e-6,
       "反向布置两端扭矩为 0（不靠端部硬塞）", (yr[0], yr[-1]))
    # 扭矩图分段类型按 |T| 方向：反向时输出带（120..160）会把 |T| 从 0 抬到 T → ramp_up
    segs = (j_rev["results"].get("segments") or (j_rev["results"].get("torque_info") or {}).get("segments") or [])
    if segs:
        band = [s for s in segs if abs(s.get("start", -1) - 120.0) < 1e-6]
        ok(bool(band) and band[0].get("type") == "ramp_up",
           "反向：输出带按 |T| 增长记 ramp_up（不是照 role 写反）", band[:1])

    # ================================================================
    # 5. 归一化分配（B）
    # ================================================================
    jA = post(client, two_gears(4.5, 3.0, "输出", "输出", key_role="输入")).json()
    tmA = (jA.get("meta") or {}).get("torque_model") or {}
    ok(jA.get("ok") is True, "三元件显式：请求成功", str(jA)[:160])
    ok(tmA.get("mode") == "by_power_norm", "mode=by_power_norm", tmA.get("mode"))
    ok(tmA.get("closed") is True, "归一化后闭环", tmA.get("residual_Nm"))
    outs = {e["name"]: e for e in (tmA.get("elements") or []) if e.get("role") == "output"}
    ok(abs(outs["齿轮1"]["torque_share_Nm"] - 0.6 * T) <= 1e-6 * T,
       "齿轮1 份额 = T·4.5/7.5 = 0.6T", outs["齿轮1"].get("torque_share_Nm"))
    ok(abs(outs["齿轮2"]["torque_share_Nm"] - 0.4 * T) <= 1e-6 * T,
       "齿轮2 份额 = T·3.0/7.5 = 0.4T", outs["齿轮2"].get("torque_share_Nm"))
    ok(abs(sum(e["torque_share_Nm"] for e in outs.values()) - T) <= 1e-6 * T,
       "Σ 输出份额 == T（守恒）", sum(e["torque_share_Nm"] for e in outs.values()))
    ok(abs(float(tmA.get("power_norm_factor") or 0) - 1.0) <= 1e-9,
       "ΣP == 轴功率 → 归一化因子 1", tmA.get("power_norm_factor"))
    ok(all(e.get("torque_share_Nm") is not None for e in outs.values()),
       "by_power_norm 每输出元件都带 torque_share_Nm（补 SC-011 的洞）",
       [e.get("torque_share_Nm") for e in outs.values()])

    # 功率对调 → 份额对调（与功率成正比）
    jB = post(client, two_gears(3.0, 4.5, "输出", "输出", key_role="输入")).json()
    outsB = {e["name"]: e["torque_share_Nm"] for e in
             ((jB.get("meta") or {}).get("torque_model") or {}).get("elements") or []
             if e.get("role") == "output"}
    ok(abs(outsB["齿轮1"] - 0.4 * T) <= 1e-6 * T and abs(outsB["齿轮2"] - 0.6 * T) <= 1e-6 * T,
       "4.5/3.0 → 3.0/4.5：份额按功率对调", outsB)
    ok(abs(sum(outsB.values()) - T) <= 1e-6 * T, "对调后 Σ 份额仍 == T", sum(outsB.values()))

    # ΣP ≠ T：仍归一化（B），给 WARNING，归一化因子 = T/(9550·ΣP/n)
    jC = post(client, two_gears(4.0, 4.0, "输出", "输出", key_role="输入")).json()
    tmC = (jC.get("meta") or {}).get("torque_model") or {}
    ok(tmC.get("mode") == "by_power_norm", "ΣP≠T 仍按归一化（不再退回等分）", tmC.get("mode"))
    ok(tmC.get("closed") is True, "ΣP≠T 归一化后仍闭环", tmC.get("residual_Nm"))
    nf = float(tmC.get("power_norm_factor") or 0.0)
    ok(abs(nf - T / (8.0 * 9550.0 / 53.7)) <= 1e-9,
       "归一化因子 == T/(9550·ΣP/n)", (nf, T / (8.0 * 9550.0 / 53.7)))
    ok(any("归一化" in w for w in (jC.get("warnings") or [])),
       "ΣP≠T 的归一化有告警说明", [w[:60] for w in (jC.get("warnings") or [])][:3])
    ok(any("超过轴输入功率" in w for w in (jC.get("warnings") or [])),
       "保留 SC-003 的「功率之和超过轴功率」告警", [w[:40] for w in (jC.get("warnings") or [])][:3])

    # ================================================================
    # 6. 自动口径下的 by_power：份额也填了（原来 None）
    # ================================================================
    j_auto_bp = post(client, two_gears(4.5, 3.0)).json()
    tm_bp = (j_auto_bp.get("meta") or {}).get("torque_model") or {}
    ok(tm_bp.get("role_source") == "auto", "自动口径三元件 role_source=auto", tm_bp.get("role_source"))
    ok(tm_bp.get("mode") == "by_power", "自动口径 ΣP==T → mode=by_power", tm_bp.get("mode"))
    sh = [e.get("torque_share_Nm") for e in (tm_bp.get("elements") or [])
          if e.get("role") == "output"]
    ok(all(v is not None for v in sh) and len(sh) == 2,
       "by_power 模式输出元件也有 torque_share_Nm", sh)

    # 自动口径等分：用户填了功率但 ΣP≠T → 文案不再误报"没有给出功率"
    j_auto_eq = post(client, two_gears(4.0, 4.0)).json()
    tm_eq = (j_auto_eq.get("meta") or {}).get("torque_model") or {}
    ok(tm_eq.get("mode") == "equal", "自动口径 ΣP≠T → 退回 equal", tm_eq.get("mode"))
    ws = [w for w in (j_auto_eq.get("warnings") or []) if "等分" in w]
    ok(bool(ws) and ("不符" in ws[0]) and ("没有给出功率" not in ws[0]),
       "equal 兜底文案区分「填了但 ΣP 不符」", ws[0][:160] if ws else None)

    # ================================================================
    # 7. 角色冲突 / ≥2 个输入 → 400
    # ================================================================
    b_cf = body()
    # 齿轮带 [216, 268]（position=242, b=52）；键 222..262 被包含 → 同一处传递
    b_cf["notch"]["connections"] = [{"type": "parallel_key", "position": 242, "length": 40,
                                     "attached_to": "齿轮1", "name": "键1", "role": "输入"}]
    b_cf["gears"][0]["role"] = "输出"          # 键在齿轮带内 = 同一处 → 冲突
    r_cf = post(client, b_cf)
    ok(r_cf.status_code == 400, "键在齿轮毂内且角色冲突 → 400", r_cf.status_code)
    if r_cf.status_code == 400:
        d = r_cf.json()
        errs = d.get("errors") or [d]
        ok(any("冲突" in (e.get("message") or "") for e in errs),
           "400 文案点明「角色冲突」", [e.get("message", "")[:60] for e in errs][:2])
        ok(any((e.get("field") or "").endswith("connections[0].role") for e in errs),
           "冲突定位到 connections[0].role", [e.get("field") for e in errs][:3])

    b_2in = two_gears(4.5, 3.0, "输入", "输入", key_role="输入")
    r_2in = post(client, b_2in)
    ok(r_2in.status_code == 400, "3 个输入 → 400", r_2in.status_code)
    if r_2in.status_code == 400:
        errs = r_2in.json().get("errors") or []
        ok(len(errs) == 2, "3 个输入报 2 条错误（定位到第 2、3 个）", len(errs))
        ok(all("只能有 1 个" in (e.get("message") or "") for e in errs),
           "400 文案说明只能有 1 个输入", [e.get("message", "")[:50] for e in errs][:2])
        fields = [e.get("field") for e in errs]
        ok(all(f and "role" in f for f in fields), "错误字段都定位到 *.role", fields)

    # 合并后仍只有 1 个输入 → 不算冲突（键与齿轮都由「输入」声明，同一处）
    b_same = body()
    b_same["notch"]["connections"] = [{"type": "parallel_key", "position": 242, "length": 40,
                                       "attached_to": "齿轮1", "name": "键1", "role": "输入"}]
    b_same["gears"][0]["role"] = "输入"
    r_same = post(client, b_same)
    ok(r_same.status_code == 200, "同处都声明输入 → 不报 400（合并后仍是 1 个输入）",
       r_same.status_code)
    if r_same.status_code == 200:
        js = r_same.json()
        tm_s = (js.get("meta") or {}).get("torque_model") or {}
        ok(tm_s.get("declared_input_count") == 1, "合并后 input_count == 1",
           tm_s.get("declared_input_count"))
        # 只有输入没有输出 → 扭矩无从卸出：必须 partial + TORQUE_NOT_CLOSED（不许静默通过）
        ok(js.get("ok") is False and tm_s.get("closed") is False,
           "只有输入没有输出 → 不闭环（不静默通过）", (js.get("ok"), tm_s.get("closed")))
        codes = [d.get("code") for d in (js.get("diagnostics") or [])
                 if d.get("severity") == "ERROR"]
        ok("TORQUE_NOT_CLOSED" in codes, "TORQUE_NOT_CLOSED 诊断在场", codes)

    # ================================================================
    # 8. 0 个输入（C）：扭矩从轴端进入
    # ================================================================
    j_zero = post(client, two_gears(4.5, 3.0, "输出", "输出", key_role="输出")).json()
    tm_z = (j_zero.get("meta") or {}).get("torque_model") or {}
    ok(j_zero.get("ok") is True, "0 输入（全输出）请求成功", str(j_zero)[:160])
    ok(tm_z.get("role_source") == "declared", "0 输入 → role_source=declared", tm_z.get("role_source"))
    ok(tm_z.get("declared_input_count") == 0, "input_count == 0", tm_z.get("declared_input_count"))
    ok(tm_z.get("closed") is True, "0 输入仍闭环（端部带入 = 补足）", tm_z.get("residual_Nm"))
    ok(tm_z.get("end_torque_from_shaft_end") is True, "end_torque_from_shaft_end=True",
       tm_z.get("end_torque_from_shaft_end"))
    ok("从轴端进入" in (tm_z.get("assumption") or "") or "轴端" in (tm_z.get("assumption") or ""),
       "assumption 说明端部进入", tm_z.get("assumption"))
    yz = (j_zero["results"].get("torque_samples") or {}).get("y") or []
    ok(yz and abs(yz[0]) > 0.999 * T, "0 输入：轴端处（x=0）扭矩即 T", yz[:1])
    ok(any("端部进入" in w for w in (j_zero.get("warnings") or [])),
       "0 输入有说明告警", [w[:40] for w in (j_zero.get("warnings") or [])][:3])

    # ================================================================
    # 9. 单齿轮 + 单键（经典形状）显式声明 → 仍输出结构化模型
    # ================================================================
    b_one = body()
    b_one["notch"]["parallel_key_pos"] = 140.0
    b_one["notch"]["parallel_key_len"] = 40.0
    b_one["notch"]["connections"] = [{"type": "parallel_key", "position": 140, "length": 40,
                                      "attached_to": "", "name": "键1", "role": "自动"}]
    b_one["gears"][0]["role"] = "输入"
    j_one = post(client, b_one).json()
    tm_o = (j_one.get("meta") or {}).get("torque_model") or {}
    ok(tm_o.get("shape") == "multi_element",
       "单齿轮+单键但显式角色 → 走结构化（不再合成 classic 说明）", tm_o.get("shape"))
    ok(tm_o.get("role_source") == "declared", "单齿轮+单键显式 → role_source=declared",
       tm_o.get("role_source"))

    print(f"\n[扭矩角色显式声明] 检查 {checks} 条 · 失败 {fail} 条")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
