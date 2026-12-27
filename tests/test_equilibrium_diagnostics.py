# tests/test_equilibrium_diagnostics.py
"""P1-02 / SC-007：独立力学平衡诊断 —— 门 42

`services/equilibrium.py` 不依赖计算链内部实现，用**结果量**（支反力 Fr_*_total、
轴承轴向力 Fa_*、扭矩图、挠度曲线）与输入载荷重新核对平衡；残差全部进诊断：

  · 每一项检查有**独立容差**（力/弯矩 1e-6、扭矩峰值 1e-9、9550·P/n 口径 1e-3、
    挠度边界条件 2% 最大挠度）—— 不共用一个阈值；
  · 通过 → INFO 诊断（message 带残差数值与容差）；
  · 超差且属阻断项 → ERROR → partial（把改坏的中间量暴露出来）；
  · 弯矩平衡用**带符号力臂** (x − x_A)——2026-12-27 用户裁定：外伸段支反力按严格静力
    （R_B·L = F·(x_f − x_A)），诊断与 calculators/bending_calculator.py 同源；
    跨内载荷力臂仍为 x − x_A，故无外伸载荷的工况残差逐位不变。

验收要求之一：**人为篡改关键中间结果后必须被检测到**（本门逐项注入验证）。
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

from scenarios import SCENARIOS, request_body_from_snapshot  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402
import app.service as service  # noqa: E402
from services.equilibrium import check_equilibrium, TOLERANCES  # noqa: E402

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
    # 1. 容差独立性（不共用同一阈值）
    # ================================================================
    vals = set(TOLERANCES.values())
    ok(len(vals) >= 4, "各检查容差互不相同（至少 4 档）", sorted(vals))
    ok(TOLERANCES["EQUILIBRIUM_TORQUE"] != TOLERANCES["EQUILIBRIUM_DEFLECTION_BC"],
       "扭矩峰值 与 挠度边界条件 容差不同")
    ok(TOLERANCES["EQUILIBRIUM_TORQUE_POWER"] == 1e-3,
       "9550·P/n 口径检查单独放宽到 1e-3（工程常数差 7.4e-5）")

    # ================================================================
    # 2. 全部金标工况：阻断项全部通过；残差进 meta 与 INFO 诊断
    # ================================================================
    need = ("EQUILIBRIUM_FORCE_XY", "EQUILIBRIUM_FORCE_XZ", "EQUILIBRIUM_AXIAL",
            "EQUILIBRIUM_MOMENT_XY", "EQUILIBRIUM_MOMENT_XZ",
            "EQUILIBRIUM_TORQUE", "EQUILIBRIUM_TORQUE_POWER",
            "EQUILIBRIUM_DEFLECTION_BC")
    for scen in SCENARIOS:
        b, _ = request_body_from_snapshot(os.path.join("snap", f"{scen}__golden.json"))
        r = post(client, b)
        j = r.json()
        eq = (j.get("meta") or {}).get("equilibrium") or {}
        ok(r.status_code == 200 and j.get("ok") is True
           and j.get("calculation_status") == "complete",
           f"{scen}: complete / ok=true", (r.status_code, j.get("calculation_status")))
        for code in need:
            ent = eq.get(code)
            ok(isinstance(ent, dict) and ent.get("ok") is True,
               f"{scen}: {code} 通过", ent)
            if isinstance(ent, dict):
                ok(abs(ent["residual"]) <= ent["tol"] * max(ent["scale"], 1e-12),
                   f"{scen}: {code} |残差| ≤ 容差×规模", ent)
        ds = {d["code"]: d for d in (j.get("diagnostics") or []) if d.get("stage") == "equilibrium"}
        ok(set(need) <= set(ds), f"{scen}: 每项残差都有对应诊断条目", sorted(set(ds))[:5])
        ok(all(ds[c].get("severity") == "INFO" for c in need),
           f"{scen}: 通过项 severity=INFO", {c: ds[c].get("severity") for c in need})
        ok(all("残差" in (ds[c].get("message") or "") for c in need),
           f"{scen}: 诊断 message 带残差数值", ds[need[0]].get("message")[:80])

    # ================================================================
    # 3. 外伸段载荷：严格静力口径（2026-12-27 用户裁定「严格按静力修正」）
    #    S2 外部径向力 1500 N @ 80 mm，支点跨（压力中心）175.905 ~ 300.825；
    #    严格静力：R_B·L = F·(x_f − x_A) → R_B = −1151.597，R_A = F − R_B = 2651.597；
    #    报告值符号取反 → DE −2651.597 / NDE +1151.597。
    #    （旧镜像口径：R_B = +1151.597 / R_A = 348.403 → DE −348.403 / NDE −1151.597）
    # ================================================================
    b2, _ = request_body_from_snapshot(os.path.join("snap", "S2_gear_plus_ext_load__golden.json"))
    r2 = post(client, b2)
    j2 = r2.json()
    eq2 = (j2.get("meta") or {}).get("equilibrium") or {}
    res2 = j2.get("results") or {}
    ok(eq2.get("EQUILIBRIUM_MOMENT_XY", {}).get("ok") is True,
       "S2: 严格静力口径下 xy 弯矩平衡通过（外伸载荷不再镜像）", eq2.get("EQUILIBRIUM_MOMENT_XY"))
    ok(abs(eq2.get("EQUILIBRIUM_MOMENT_XY", {}).get("residual", 1e9)) < 1e-3,
       "S2: 弯矩残差 ≈ 0（< 1e-3 N·mm）", eq2.get("EQUILIBRIUM_MOMENT_XY"))
    ok(j2.get("ok") is True and j2.get("calculation_status") == "complete",
       "S2: 无披露项、整体 complete", (j2.get("ok"), j2.get("calculation_status")))
    ok(not any(d.get("code") == "EQUILIBRIUM_MOMENT_XY_PHYSICAL"
               for d in (j2.get("diagnostics") or [])),
       "S2: 披露项 EQUILIBRIUM_MOMENT_XY_PHYSICAL 已随统一口径移除")

    ful = {row["side"]: float(row["fulcrum"])
           for row in (j2.get("meta") or {}).get("bearings") or []}
    xa, xb = ful["DE"], ful["NDE"]
    ok(xa < xb, "S2: DE 支点在 NDE 左侧（压力中心顺序）", (xa, xb))
    L = xb - xa
    F, xf = 1500.0, 80.0
    R_B = F * (xf - xa) / L
    R_A = F - R_B
    ok(abs(-R_A - (-2651.5970220941404)) < 1e-6 and abs(-R_B - 1151.5970220941404) < 1e-6,
       "S2: 闭式解 R_A=2651.597 / R_B=−1151.597（报告值 −R）", (-R_A, -R_B))
    ok(abs(res2.get("FR_extFr_xy_DE_bearing", 0.0) - (-R_A)) < 1e-6,
       "S2: API 外部径向力 DE 支反力 == −R_A（严格静力）", res2.get("FR_extFr_xy_DE_bearing"))
    ok(abs(res2.get("FR_extFr_xy_NDE_bearing", 0.0) - (-R_B)) < 1e-6,
       "S2: API 外部径向力 NDE 支反力 == −R_B（符号与镜像口径相反）",
       res2.get("FR_extFr_xy_NDE_bearing"))

    # 右外伸（载荷在 NDE 之外）：R_A = −F·a/L（负）、R_B = F + F·a/L（> F）
    b3 = json.loads(json.dumps(b2))
    for ld in b3["ext_loads"]:
        if ld.get("type") == "radial":
            ld["position"] = 380.0
    j3 = post(client, b3).json()
    res3 = j3.get("results") or {}
    eq3 = (j3.get("meta") or {}).get("equilibrium") or {}
    F3, xf3 = 1500.0, 380.0
    R_B3 = F3 * (xf3 - xa) / L
    R_A3 = F3 - R_B3
    ok(R_A3 < 0 and R_B3 > F3, "右外伸闭式解：R_A < 0、R_B > F", (R_A3, R_B3))
    ok(abs(res3.get("FR_extFr_xy_DE_bearing", 0.0) - (-R_A3)) < 1e-6
       and abs(res3.get("FR_extFr_xy_NDE_bearing", 0.0) - (-R_B3)) < 1e-6,
       "右外伸：DE/NDE 支反力 == 严格静力闭式解",
       (res3.get("FR_extFr_xy_DE_bearing"), res3.get("FR_extFr_xy_NDE_bearing")))
    ok(eq3.get("EQUILIBRIUM_MOMENT_XY", {}).get("ok") is True,
       "右外伸：xy 弯矩平衡通过", eq3.get("EQUILIBRIUM_MOMENT_XY"))

    # 跨内载荷（S1，无外伸）：支反力必须与金标逐位一致（本次改动不得影响跨内）
    j1 = post(client, body()).json()
    eq1 = (j1.get("meta") or {}).get("equilibrium") or {}
    ok(eq1.get("EQUILIBRIUM_MOMENT_XY", {}).get("ok") is True,
       "S1（无外伸载荷）：xy 弯矩平衡通过", eq1.get("EQUILIBRIUM_MOMENT_XY"))
    g1 = json.load(open(os.path.join(HERE, "snap",
                                     "S1_single_gear_parallel_key__golden.json"),
                        encoding="utf-8"))["params"]

    def _g(v):
        return float(v["__float__"]) if isinstance(v, dict) and "__float__" in v else v

    for k in ("Fr_xy_DE_total", "Fr_xy_NDE_total", "Fr_xz_DE_total", "Fr_xz_NDE_total"):
        ok((j1.get("results") or {}).get(k) == _g(g1.get(k)),
           f"S1 跨内载荷：{k} 与金标逐位一致", ((j1.get("results") or {}).get(k), _g(g1.get(k))))

    # ---- 3b. 轴向力符号口径：单侧固定/单侧固定 时 Fa_NDE 必为负（NDE 只能往 − 推） ----
    # 旧代码 else 分支写成 +|Fs_DE + ΣFa|（丢了负号）→ 平衡诊断报 ERROR；此处用
    # 「齿轮2 放在支点外 80 mm」的工况强制走该分支（DE 侧径向力大 → Fs_DE 大）。
    b4 = json.loads(json.dumps(body()))
    g_2 = dict(b4["gears"][0])
    g_2["name"] = "齿轮2"
    g_2["position"] = 80.0
    b4["gears"] = [dict(b4["gears"][0], power_kW=5.0), dict(g_2, power_kW=5.0)]
    j4 = post(client, b4).json()
    eq4 = (j4.get("meta") or {}).get("equilibrium") or {}
    res4 = j4.get("results") or {}
    ok(j4.get("calculation_status") == "complete" and j4.get("ok") is True,
       "两齿轮（其一在支点外）：axial 平衡通过、整体 complete",
       (j4.get("calculation_status"), eq4.get("EQUILIBRIUM_AXIAL")))
    ok(eq4.get("EQUILIBRIUM_AXIAL", {}).get("ok") is True,
       "两齿轮（其一在支点外）：EQUILIBRIUM_AXIAL 通过", eq4.get("EQUILIBRIUM_AXIAL"))
    fa_de = res4.get("Fa_DE_bearing", 0.0)
    fa_nde = res4.get("Fa_NDE_bearing", 0.0)
    sum_fa = sum(g.get("force_axial", 0.0) for g in (j4.get("loads") or {}).get("gears") or [])
    if sum_fa == 0.0:
        sum_fa = res4.get("gear_force_axial", 0.0)
    ok(fa_de > 0 and fa_nde < 0, "单侧固定/单侧固定：Fa_DE > 0、Fa_NDE < 0（方向符号）", (fa_de, fa_nde))
    ok(abs(fa_de + fa_nde + sum_fa) < 1e-6 * max(abs(fa_de), 1.0),
       "Fa_DE + Fa_NDE + ΣFa == 0", (fa_de, fa_nde, sum_fa))

    # ================================================================
    # 4. 注入篡改：关键中间结果被改坏 → 独立诊断必须检出（ERROR → partial）
    # ================================================================
    orig_core = service.run_core

    def tampered(mutator, label, expect_codes):
        def fake(p, chain=None, diagnostics=None):
            out = orig_core(p, chain=chain, diagnostics=diagnostics)
            params = out[0]
            mutator(params)
            return out
        service.run_core = fake
        try:
            r = post(client, body())
        finally:
            service.run_core = orig_core
        jj = r.json()
        codes = [d.get("code") for d in (jj.get("diagnostics") or [])
                 if d.get("severity") == "ERROR"]
        ok(r.status_code == 200 and jj.get("ok") is False
           and jj.get("calculation_status") == "partial",
           f"[篡改] {label} → partial/ok=false", (r.status_code, jj.get("calculation_status")))
        ok(all(c in codes for c in expect_codes),
           f"[篡改] {label} → 检出 {expect_codes}", codes[:6])

    tampered(lambda p: p.__setitem__("Fr_xy_DE_total", p["Fr_xy_DE_total"] + 100.0),
             "DE 总支反力 +100 N", ["EQUILIBRIUM_FORCE_XY"])
    tampered(lambda p: p.__setitem__("Fr_xy_NDE_total", p["Fr_xy_NDE_total"] - 100.0),
             "NDE 总支反力 −100 N", ["EQUILIBRIUM_FORCE_XY", "EQUILIBRIUM_MOMENT_XY"])
    tampered(lambda p: p.__setitem__("Fr_xz_NDE_total", p["Fr_xz_NDE_total"] - 50.0),
             "NDE xz 支反力 −50 N", ["EQUILIBRIUM_FORCE_XZ", "EQUILIBRIUM_MOMENT_XZ"])
    tampered(lambda p: p.__setitem__("Fa_DE_bearing", p["Fa_DE_bearing"] + 200.0),
             "Fa_DE +200 N", ["EQUILIBRIUM_AXIAL"])
    tampered(lambda p: p.__setitem__("torque_value", p["torque_value"] * 1.01),
             "torque_value +1%", ["EQUILIBRIUM_TORQUE"])
    tampered(lambda p: setattr(p["gears"][0], "force_tangential",
                               p["gears"][0].force_tangential * 1.02),
             "齿轮切向力 +2%", ["EQUILIBRIUM_FORCE_XZ", "EQUILIBRIUM_MOMENT_XZ"])

    # 篡改挠度曲线 → 边界条件只走 WARNING（diagrams 辅助产物，不降级）
    orig_dg = service.build_diagrams

    def bad_dg(params, chain):
        dg, warns = orig_dg(params, chain)
        df = dg.get("deflection") or {}
        ys = df.get("total_um")
        if ys:
            # 在支点附近把挠度整体抬高（不是测量噪声量级）
            df["total_um"] = [v + 5.0 for v in ys]
        return dg, warns

    service.build_diagrams = bad_dg
    try:
        jj = post(client, body()).json()
    finally:
        service.build_diagrams = orig_dg
    eqb = (jj.get("meta") or {}).get("equilibrium") or {}
    ok(eqb.get("EQUILIBRIUM_DEFLECTION_BC", {}).get("ok") is False,
       "[篡改] 挠度曲线 +5μm → 边界条件检查失败", eqb.get("EQUILIBRIUM_DEFLECTION_BC"))
    d = next((x for x in (jj.get("diagnostics") or [])
              if x.get("code") == "EQUILIBRIUM_DEFLECTION_BC"), {})
    ok(d.get("severity") == "ERROR" and jj.get("calculation_status") == "partial",
       "[篡改] 挠度边界条件失败 → ERROR/partial", (d.get("severity"), jj.get("calculation_status")))

    # ================================================================
    # 5. 诊断模块直接单测：篡改 dict 入参即可被检出（不需要起服务）
    # ================================================================
    from app.schemas import CalculateRequest  # noqa: E402
    from app.service import build_params  # noqa: E402
    p = build_params(CalculateRequest.model_validate(body()))
    with contextlib.redirect_stdout(io.StringIO()):
        p, chain = orig_core(p)
    good, _ = check_equilibrium(p, None)
    ok(good and all(c["ok"] for c in good if c["blocking"]),
       "直接调用：基准 params 全部阻断项通过", [(c["code"], c["ok"]) for c in good if not c["ok"]])
    p["Fr_xy_DE_total"] = p["Fr_xy_DE_total"] + 1.0
    bad, summary = check_equilibrium(p, None)
    ok(any(c["code"] == "EQUILIBRIUM_FORCE_XY" and not c["ok"] for c in bad),
       "直接调用：+1 N 篡改即被检出（1e-6 相对容差）",
       summary.get("EQUILIBRIUM_FORCE_XY"))

    # 回归护栏：注入**旧镜像口径**的支反力 → 现在必须被判为不平衡（阻断）。
    # 若有人把外伸段改回镜像力臂，本门立即变红。
    # ⚠️ 镜像值**当场按旧公式算**，不从金标文件读 —— S2 金标已重签为严格静力值，
    #    若从金标取「旧值」，重签后护栏会静默失效（实测 2026-12-27 重签后正是如此）。
    p2 = build_params(CalculateRequest.model_validate(b2))
    with contextlib.redirect_stdout(io.StringIO()):
        p2, _ = orig_core(p2)
    a_mirror = xa - xf                                  # 旧口径：a = x_A − x_f
    R_B_m = F * a_mirror / L                            # 镜像：R_B = F·a/L
    R_A_m = F - R_B_m
    p2["Fr_xy_DE_total"] += (-R_A_m) - p2["FR_extFr_xy_DE_bearing"]
    p2["Fr_xy_NDE_total"] += (-R_B_m) - p2["FR_extFr_xy_NDE_bearing"]
    bad2, sum2 = check_equilibrium(p2, None)
    mom2 = sum2.get("EQUILIBRIUM_MOMENT_XY", {})
    ok(mom2.get("ok") is False,
       "镜像口径（旧金标支反力）在严格静力诊断下被判不平衡", mom2)
    ok(abs(mom2.get("residual", 0.0)) > 1e4,
       "镜像口径残差量级 > 1e4 N·mm（非数值噪声）", mom2.get("residual"))

    print(f"\n[独立力学平衡诊断] 检查 {checks} 条 · 失败 {fail} 条")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
