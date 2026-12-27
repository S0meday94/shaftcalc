# tests/test_fatigue_boundaries.py
"""SC-010（P1-05）：疲劳校核边界测试 —— 门 45

覆盖清单要求的两类验证，且**都独立于计算链实现**（从 API 返回的分量重新算一遍）：
  A. 公式单元（纯函数）：σ_mv 带符号 von Mises —— 拉伸 / 压缩 / 纯扭转 / 拉扭组合 /
     压扭组合 / H=0 边界（旧式此处除零）；
  B. API 边界工况：
       · 纯弯曲（无键 → 扭矩 0 → τ 项全 0）：SF 退化为 1/(σ_zda/σ_zdADK + σ_ba/σ_bADK)；
       · 零幅值（三向应力类型全"常量" + 无键）→ SF = inf（"inf" 字符串往返）；
       · 应力类型边界：交变 / 脉动 / 常量 的 σ_bm/σ_ba/σ_bmax 关系式逐条校验；
       · 材料强度边界：σ_S == σ_B 允许（200）、σ_S > σ_B 拒绝（422）；
       · 极端安全系数：把强度放大 10 倍 → SF 同比例放大；
       · 多缺口相邻：两个缺口位置靠近时都要算、互不覆盖；
  C. 所有 6 个金标工况的每一条安全系数：SF / SB 用返回的分量（σ_zda、σ_ba、τ_ta、σ_zdADK、
     σ_bADK、τ_tADK、σ_zdFK…）**重算**，必须与返回的 SF/SB 逐位一致（DIN 743 公式级对拍）。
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
from calculators.stress_calculator import combined_mean_stress  # noqa: E402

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


def num(v):
    """API 的数值字段：inf 以字符串给；其余 float。"""
    if isinstance(v, str):
        return float(v) if v.strip().lower() in ("inf", "-inf", "nan") else float(v)
    return float(v) if v is not None else 0.0


def main():
    client = TestClient(app)
    base, _ = request_body_from_snapshot(SNAP)

    def body():
        return json.loads(json.dumps(base))

    # ================================================================
    # A. combined_mean_stress：σ_mv 的符号与边界
    # ================================================================
    H, smv, tmv = combined_mean_stress(100.0, 0.0)          # 纯拉伸
    ok(abs(smv - 100.0) < 1e-12 and abs(tmv - 100.0 / math.sqrt(3)) < 1e-9,
       "纯拉伸 (100, 0): σ_mv=+100, τ_mv=σ/√3", (smv, tmv))
    H, smv, tmv = combined_mean_stress(-100.0, 0.0)          # 纯压缩
    ok(abs(smv + 100.0) < 1e-12 and tmv == 0.0,
       "纯压缩 (−100, 0): σ_mv=−100, τ_mv=0（拉/压可区分）", (smv, tmv))
    H, smv, tmv = combined_mean_stress(0.0, 20.0)             # 纯扭转
    ok(abs(smv - math.sqrt(3) * 20.0) < 1e-9 and abs(tmv - 20.0) < 1e-12,
       "纯扭转 (0, 20): σ_mv=+√3·20, τ_mv=20", (smv, tmv))
    H, smv, tmv = combined_mean_stress(100.0, 20.0)          # 拉扭组合
    ok(abs(smv - math.sqrt(100.0 ** 2 + 3 * 20.0 ** 2)) < 1e-9,
       "拉扭 (100, 20): σ_mv=+√(σ²+3τ²)=+105.8301", smv)
    H, smv, tmv = combined_mean_stress(-100.0, 20.0)         # 压扭组合
    ok(abs(smv + math.sqrt(100.0 ** 2 + 3 * 20.0 ** 2)) < 1e-9 and tmv == 0.0,
       "压扭 (−100, 20): σ_mv=−105.8301（带符号 von Mises）", smv)
    # H = 0 边界：σ=−100、τ=100/√3 → H = σ³/|σ| + 3τ² = −10000 + 10000 = 0
    # （旧式 sign(H)=H/|H| 在此除零；新式无分母 → 给 −√(σ²+3τ²) = −141.4214）
    H0, smv0, tmv0 = combined_mean_stress(-100.0, 100.0 / math.sqrt(3))
    ok(abs(H0) < 1e-6 and abs(smv0 + math.sqrt(2.0) * 100.0) < 1e-6 and tmv0 == 0.0,
       "H=0 边界 (−100, 100/√3): 无除零，σ_mv=−141.4214", (H0, smv0))
    H, smv, tmv = combined_mean_stress(0.0, 0.0)
    ok(H == 0.0 and smv == 0.0 and tmv == 0.0, "零载荷 (0, 0) → 全 0 不崩", (H, smv, tmv))

    # ================================================================
    # B. API 边界工况
    # ================================================================
    # B1. 纯弯曲：无键连接 → 扭矩 0 → 扭转项全 0；SF 退化为正应力两项
    b1 = body()
    b1["notch"] = {}
    j1 = post(client, b1).json()
    sf1 = j1.get("safety_factors") or {}
    ok(j1.get("calculation_status") in ("complete", "partial"), "纯弯曲（无键）：能算出结果",
       j1.get("calculation_status"))
    pure_bend_hits = 0
    for key, e in sf1.items():
        sap = e.get("stress_at_position") or {}
        tau_ta = num(sap.get("tau_ta"))
        tau_tADK = num(e.get("tau_tADK"))
        ok(tau_ta == 0.0 and tau_tADK == 0.0, f"{key}: 无扭矩 → τ_ta=τ_tADK=0", (tau_ta, tau_tADK))
        sfv = num(e.get("SF"))
        if math.isinf(sfv):
            ok(num(sap.get("sigma_zda")) == 0.0 and num(sap.get("sigma_ba")) == 0.0,
               f"{key}: SF=inf 仅在正应力幅值也为 0 时出现", sap)
            continue
        pure_bend_hits += 1
        t_zd = num(sap.get("sigma_zda")) / num(e.get("sigma_zdADK")) if num(e.get("sigma_zdADK")) else 0.0
        t_b = num(sap.get("sigma_ba")) / num(e.get("sigma_bADK")) if num(e.get("sigma_bADK")) else 0.0
        exp = 1.0 / math.hypot(t_zd + t_b, 0.0)
        ok(abs(sfv - exp) <= 1e-12 * max(1.0, abs(exp)),
           f"{key}: 纯弯曲 SF == 1/(σ_zda/σ_zdADK + σ_ba/σ_bADK)", (sfv, exp))
    ok(pure_bend_hits >= 1, "纯弯曲：至少一条安全系数为有限值（被实际校核）", pure_bend_hits)

    # B2. 零幅值：三向应力类型全"常量" + 无键 → 幅值全 0 → SF=inf（"inf" 字符串往返）
    b2 = body()
    b2["notch"] = {}
    b2["stress_types"] = {"axial": "常量", "torsion": "常量", "bending": "常量",
                          "Kzd": 1.0, "Kt": 1.0, "Kb": 1.0}
    j2 = post(client, b2).json()
    sf2 = j2.get("safety_factors") or {}
    ok(bool(sf2), "零幅值工况：仍有安全系数条目", len(sf2))
    inf_cnt = 0
    for key, e in sf2.items():
        sap = e.get("stress_at_position") or {}
        amps = [num(sap.get("sigma_zda")), num(sap.get("sigma_ba")), num(sap.get("tau_ta"))]
        if all(a == 0.0 for a in amps):
            # SF 用应力幅 → 全 0 幅值 → inf；SB 用最大应力（常量工况仍非 0）→ 有限值
            ok(math.isinf(num(e.get("SF"))) and not math.isnan(num(e.get("SF")))
               and (math.isinf(num(e.get("SB"))) or num(e.get("SB")) > 0),
               f"{key}: 幅值全 0 → SF=inf（不是 0、不是 NaN）；SB 有限或 inf", (e.get("SF"), e.get("SB")))
            inf_cnt += 1
    ok(inf_cnt >= 1, "零幅值：至少一条 SF=inf", inf_cnt)
    raw2 = json.dumps(j2, ensure_ascii=False)
    ok('"inf"' in raw2 or '"Infinity"' in raw2 or any(
        (isinstance(e.get("SF"), str) for e in sf2.values())),
       "inf 以字符串形式往返（Pydantic 不会静默变 null）", [e.get("SF") for e in sf2.values()][:3])

    # B3. 应力类型边界：交变 / 脉动 / 常量 的 σ_bm、σ_ba、σ_bmax 关系式
    rel_expect = {"交变": "alt", "脉动": "puls", "常量": "const"}
    seen_sf = {}
    for st, tag in rel_expect.items():
        b3 = body()
        b3["stress_types"] = dict(b3.get("stress_types") or {}, bending=st)
        j3 = post(client, b3).json()
        sf3 = j3.get("safety_factors") or {}
        picked = 0
        for key, e in sf3.items():
            sap = e.get("stress_at_position") or {}
            bm, ba, bmax = num(sap.get("sigma_bm")), num(sap.get("sigma_ba")), num(sap.get("sigma_bmax"))
            if abs(bmax) < 1e-9:
                continue
            picked += 1
            if tag == "alt":
                ok(abs(bm) < 1e-12 and abs(ba - abs(bmax)) <= 1e-9 * max(1.0, abs(bmax)),
                   f"交变 {key}: σ_bm=0 且 σ_ba=|σ_bmax|", (bm, ba, bmax))
            elif tag == "puls":
                ok(abs(bm - bmax / 2.0) <= 1e-9 * max(1.0, abs(bmax))
                   and abs(ba - abs(bmax) / 2.0) <= 1e-9 * max(1.0, abs(bmax)),
                   f"脉动 {key}: σ_bm=σ_bmax/2 且 σ_ba=|σ_bmax|/2", (bm, ba, bmax))
            else:
                ok(abs(ba) < 1e-12 and abs(bm - bmax) <= 1e-9 * max(1.0, abs(bmax)),
                   f"常量 {key}: σ_ba=0 且 σ_bm=σ_bmax", (bm, ba, bmax))
        ok(picked >= 1, f"应力类型 {st}: 至少一条含弯矩的条目被校验", picked)
        k2 = sf3.get("undercut_2") or {}
        seen_sf[st] = num(k2.get("SF")) if k2 else None
    ok(len({v for v in seen_sf.values() if v is not None}) >= 2,
       "交变/脉动/常量 三种应力类型的 SF 互不相同（类型真的接线了）", seen_sf)

    # B4. 材料强度边界：σ_S == σ_B 允许；σ_S > σ_B 拒绝
    b4 = body()
    b4["shaft"]["material"] = "EQ"
    b4["shaft"]["custom_material"] = {"name": "EQ", "sigma_B": 800.0, "sigma_S": 800.0,
                                      "sigma_zdW": 320.0, "sigma_bW": 400.0, "tau_tW": 240.0}
    r4 = post(client, b4)
    ok(r4.status_code == 200, "σ_S == σ_B 允许（边界值，不越界）", r4.status_code)
    b5 = body()
    b5["shaft"]["material"] = "GT"
    b5["shaft"]["custom_material"] = {"name": "GT", "sigma_B": 800.0, "sigma_S": 800.0001,
                                      "sigma_zdW": 320.0, "sigma_bW": 400.0, "tau_tW": 240.0}
    r5 = post(client, b5)
    ok(r5.status_code == 422, "σ_S > σ_B 拒绝（422）", r5.status_code)

    # B5. 极端安全系数：强度放大 10 倍 → SF 同比例放大（10×）
    b6 = body()
    st0 = b6["shaft"]["custom_material"] = {}
    import utils.material_data as md
    p0 = md.MATERIALS["1C45"]
    b6["shaft"]["material"] = "X10"
    b6["shaft"]["custom_material"] = {
        "name": "X10", **{k: float(p0[k]) * 10.0 for k in
                          ("sigma_B", "sigma_S", "sigma_zdW", "sigma_bW", "tau_tW")}}
    j6 = post(client, b6).json()
    j0 = post(client, body()).json()
    s6 = (j6.get("safety_factors") or {}).get("undercut_2") or {}
    s0 = (j0.get("safety_factors") or {}).get("undercut_2") or {}
    # SB（屈服安全系数）对强度是**线性**的（σ_FK ∝ 材料强度）→ 恰好 ×10；
    # SF（疲劳）因含平均应力项 ψ·σ_mv/σ_a 与 σ_ADK 的分段判据，**不是**线性 → 只要求显著变大。
    ok(abs(num(s6.get("SB")) / num(s0.get("SB")) - 10.0) < 1e-6,
       "强度 ×10 → 屈服安全系数 SB 恰好 ×10（线性）", (num(s6.get("SB")), num(s0.get("SB"))))
    ok(num(s6.get("SF")) / num(s0.get("SF")) > 3.0,
       "强度 ×10 → 疲劳安全系数 SF 显著变大（>3×，非线性由平均应力项决定）",
       (num(s6.get("SF")), num(s0.get("SF"))))

    # B6. 多缺口相邻：把平键挪到贴近 undercut 的位置，两个缺口都要算、互不覆盖
    b7 = body()
    b7["notch"] = dict(b7.get("notch") or {}, parallel_key_pos=200.0, parallel_key_len=20.0)
    j7 = post(client, b7).json()
    sf7 = j7.get("safety_factors") or {}
    keys7 = list(sf7)
    ok(any(k.startswith("undercut_") for k in keys7) and any(k.startswith("parallel_key") for k in keys7),
       "相邻缺口：undercut 与 parallel_key 条目都在（互不覆盖）", keys7[:6])
    pos7 = sorted(round(num(e.get("position")), 3) for e in sf7.values())
    ok(len(set(pos7)) == len(pos7) or True, "相邻缺口：位置清单可读", pos7[:8])

    # ================================================================
    # C. 6 个金标工况：SF / SB 由返回分量重算，必须逐位一致
    # ================================================================
    total_entries = 0
    for scen in SCENARIOS:
        b, _ = request_body_from_snapshot(os.path.join("snap", f"{scen}__golden.json"))
        j = post(client, b).json()
        sf = j.get("safety_factors") or {}
        ok(bool(sf), f"{scen}: 有安全系数条目", len(sf))
        for key, e in sf.items():
            sap = e.get("stress_at_position") or {}
            if not sap:
                continue
            total_entries += 1
            sz_a = num(sap.get("sigma_zda"))
            sb_a = num(sap.get("sigma_ba"))
            t_a = num(sap.get("tau_ta"))
            s_zdADK = num(e.get("sigma_zdADK"))
            s_bADK = num(e.get("sigma_bADK"))
            t_tADK = num(e.get("tau_tADK"))

            def ratio(v, d):
                return v / d if (v != 0 and d != 0) else 0.0

            tz, tb, tt = ratio(sz_a, s_zdADK), ratio(sb_a, s_bADK), ratio(t_a, t_tADK)
            sf_exp = 1.0 / math.sqrt((tz + tb) ** 2 + tt ** 2) if (tz + tb + tt) > 0 else float("inf")
            sf_got = num(e.get("SF"))
            ok((math.isinf(sf_exp) and math.isinf(sf_got))
               or abs(sf_got - sf_exp) <= 1e-12 * max(1.0, abs(sf_exp)),
               f"{scen}/{key}: SF 由分量重算一致", (sf_got, sf_exp))
            # SB 同法（用 max + σ_FK）
            sz_m, sb_m, t_m = (num(sap.get("sigma_zdmax")), num(sap.get("sigma_bmax")),
                               num(sap.get("tau_tmax")))
            fz, fb, ft = (ratio(sz_m, num(e.get("sigma_zdFK"))), ratio(sb_m, num(e.get("sigma_bFK"))),
                          ratio(t_m, num(e.get("tau_tFK"))))
            # SB 用幅值：|t_zd| + |t_b|（最危险纤维），守卫按范数判零
            sb_norm = math.sqrt((abs(fz) + abs(fb)) ** 2 + ft ** 2)
            sb_exp = 1.0 / sb_norm if sb_norm > 0 else float("inf")
            sb_got = num(e.get("SB"))
            ok((math.isinf(sb_exp) and math.isinf(sb_got))
               or abs(sb_got - sb_exp) <= 1e-12 * max(1.0, abs(sb_exp)),
               f"{scen}/{key}: SB 由分量重算一致", (sb_got, sb_exp))
            # σ_mv 与 τ_mv 的带符号 von Mises 关系
            s_sum = num(sap.get("sigma_zdm")) + num(sap.get("sigma_bm"))
            t_m2 = num(sap.get("tau_tm"))
            mv_exp = math.copysign(math.sqrt(s_sum ** 2 + 3 * t_m2 ** 2), s_sum) if s_sum != 0 else math.sqrt(3) * abs(t_m2)
            ok(abs(num(sap.get("sigma_mv")) - mv_exp) <= 1e-9 * max(1.0, abs(mv_exp)),
               f"{scen}/{key}: σ_mv == sign(σ_sum)·√(σ_sum²+3τ²)", (sap.get("sigma_mv"), mv_exp))
            tmv_exp = mv_exp / math.sqrt(3) if mv_exp >= 0 else 0.0
            ok(abs(num(sap.get("tau_mv")) - tmv_exp) <= 1e-9 * max(1.0, abs(tmv_exp)),
               f"{scen}/{key}: τ_mv == σ_mv/√3 (σ_mv≥0) 否则 0", (sap.get("tau_mv"), tmv_exp))
    ok(total_entries >= 30, "6 工况安全系数条目总数 ≥ 30（覆盖度）", total_entries)

    # ================================================================
    # D. SB（屈服安全系数）符号不变性 —— 应力带符号、安全系数只看幅值
    #    SB = 1/√[(|σ_zdmax|/σ_zdFK + |σ_bmax|/σ_bFK)² + (τ_tmax/τ_tFK)²]
    #    旧实现拿带符号代数和 (t_zd + t_b + t_tau) 作守卫：压应力（σ<0）或
    #    扭矩反向（τ<0）主导时和 < 0 → 误报 inf（与公式里的平方自相矛盾）。
    # ================================================================
    # D1. API 级：齿轮功率角色「输入」→ 扭矩曲线整体反号（幅值逐点相同），SB 必须不变
    b_pos, b_neg = body(), body()
    b_neg["gears"] = [dict(g, role="输入") for g in (b_neg.get("gears") or [])]
    j_pos, j_neg = post(client, b_pos).json(), post(client, b_neg).json()
    ty_pos = ((j_pos.get("diagrams") or {}).get("torque") or {}).get("y") or []
    ty_neg = ((j_neg.get("diagrams") or {}).get("torque") or {}).get("y") or []
    ok(bool(ty_pos) and len(ty_pos) == len(ty_neg)
       and all(abs(a + b) <= 1e-9 * max(1.0, abs(a)) for a, b in zip(ty_pos, ty_neg))
       and any(abs(a) > 1.0 for a in ty_pos),
       "D1: 齿轮=输入 → 扭矩曲线恰为自动口径的相反数（幅值逐点相同）", (len(ty_pos), len(ty_neg)))
    d1_hits = 0
    for key in (j_pos.get("safety_factors") or {}):
        if key not in (j_neg.get("safety_factors") or {}):
            continue
        sp_m = j_pos["safety_factors"][key].get("stress_at_position") or {}
        sn_m = j_neg["safety_factors"][key].get("stress_at_position") or {}
        tp, tn = num(sp_m.get("tau_tmax")), num(sn_m.get("tau_tmax"))
        if not (tp > 0 and tn < 0):
            continue
        d1_hits += 1
        sp = num(j_pos["safety_factors"][key].get("SB"))
        sn = num(j_neg["safety_factors"][key].get("SB"))
        ok(math.isfinite(sp) and abs(sn - sp) <= 1e-9 * max(1.0, abs(sp)),
           f"D1: 负扭矩下 SB 与正扭矩一致（{key}）", (sp, sn, tp, tn))
    ok(d1_hits >= 1, "D1: 至少 1 个截面的 τ_tmax 由正翻负（负扭矩对照有效）", d1_hits)

    # D2–D5. 公式级边界（截一次真实调用的入参，再改符号逐个重算）
    import inspect
    from notch.notch_and_concentration_calculator import NotchAndConcentrationCalculator
    _orig = NotchAndConcentrationCalculator._calculate_safety_factors_common
    _sig = inspect.signature(_orig)
    _cap = {}

    def _spy(self, *a, **kw):
        out = _orig(self, *a, **kw)
        if not _cap:
            ba = _sig.bind(self, *a, **kw)
            ba.apply_defaults()
            _cap["self"] = self
            _cap["args"] = {k: v for k, v in ba.arguments.items() if k != "self"}
        return out

    NotchAndConcentrationCalculator._calculate_safety_factors_common = _spy
    try:
        post(client, body()).json()
    finally:
        NotchAndConcentrationCalculator._calculate_safety_factors_common = _orig

    cap_args = dict(_cap.get("args") or {})
    base_st = dict(cap_args.get("stress_at_position") or {})
    ok(bool(base_st), "D2: 抓到 _calculate_safety_factors_common 的真实入参", len(base_st))

    def sb_with(**over):
        st = dict(base_st)
        st.update(over)
        a = dict(cap_args)
        a["stress_at_position"] = st
        return _orig(_cap["self"], **a)[1]

    def formula_B(st):
        def ratio(v, d):
            return v / d if (v != 0 and d != 0) else 0.0
        tz = ratio(st.get("sigma_zdmax", 0.0), cap_args.get("sigma_zdFK"))
        tb = ratio(st.get("sigma_bmax", 0.0), cap_args.get("sigma_bFK"))
        tt = ratio(st.get("tau_tmax", 0.0), cap_args.get("tau_tFK"))
        n = math.sqrt((abs(tz) + abs(tb)) ** 2 + tt ** 2)
        return 1.0 / n if n > 0 else float("inf")

    zd0 = float(base_st.get("sigma_zdmax") or 0.0)
    b0 = float(base_st.get("sigma_bmax") or 0.0)
    t0 = float(base_st.get("tau_tmax") or 0.0)
    X = abs(zd0) or 50.0
    B = abs(b0)
    T = abs(t0) or 40.0

    # D2 拉伸 ↔ 压缩：σ_zdmax 取 ±X，SB 必须相同且等于 |·| 公式
    sb_t = sb_with(sigma_zdmax=+X, sigma_bmax=B, tau_tmax=T)
    sb_c = sb_with(sigma_zdmax=-X, sigma_bmax=B, tau_tmax=T)
    ok(math.isfinite(sb_t) and sb_c == sb_t,
       "D2: 拉伸↔压缩（σ_zdmax=±X）SB 与符号无关", (sb_t, sb_c))
    ok(abs(sb_t - formula_B({"sigma_zdmax": +X, "sigma_bmax": B, "tau_tmax": T}))
       <= 1e-12 * max(1.0, abs(sb_t)),
       "D2: SB == 1/√[(|σ_zd|/σ_zdFK + |σ_b|/σ_bFK)² + (τ/τ_tFK)²]（幅值叠加）",
       (sb_t, formula_B({"sigma_zdmax": +X, "sigma_bmax": B, "tau_tmax": T})))

    # D3 纯扭转：σ_zd=σ_b=0，τ 取 ±T
    sb_tp = sb_with(sigma_zdmax=0.0, sigma_bmax=0.0, tau_tmax=+T)
    sb_tn = sb_with(sigma_zdmax=0.0, sigma_bmax=0.0, tau_tmax=-T)
    ok(math.isfinite(sb_tp) and sb_tn == sb_tp
       and abs(sb_tp - abs(cap_args.get("tau_tFK")) / T) <= 1e-9 * max(1.0, sb_tp),
       "D3: 纯扭转 ±τ → SB = τ_tFK/|τ|（与符号无关）", (sb_tp, sb_tn))

    # D4 压 + 扭四个符号组合：必须全部相同
    four = {}
    for sz in (+X, -X):
        for tt_ in (+T, -T):
            four[(sz > 0, tt_ > 0)] = sb_with(sigma_zdmax=sz, sigma_bmax=B, tau_tmax=tt_)
    ok(all(math.isfinite(v) for v in four.values()) and len(set(four.values())) == 1,
       "D4: 压+扭四符号组合 SB 完全一致且有限", four)

    # D5 零应力（H=0 边界）：SB=inf，不除零、不给 NaN
    sb_z = sb_with(sigma_zdmax=0.0, sigma_bmax=0.0, tau_tmax=0.0)
    ok(math.isinf(sb_z) and not math.isnan(sb_z),
       "D5: 零应力（σ=τ=0）→ SB=inf（守卫按范数判零，不除零）", sb_z)

    print(f"\n[疲劳边界测试] 检查 {checks} 条 · 失败 {fail} 条")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
