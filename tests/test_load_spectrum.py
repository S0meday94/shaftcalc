# tests/test_load_spectrum.py
"""门 24：载荷谱 / DIN 743-4 有限寿命校核（Miner-extended）金标与不变量

金标来源：`raw/载荷谱编制与DIN743-4有限寿命校核模板_20261001.docx` 的
**示例 A（纯扭谱）与示例 B（弯扭双谱）**的印刷数字 —— 这是外部独立来源，
不是我们自己算一遍再冻起来（那只能证明"没变"，不能证明"算对"）。

覆盖：
  ① 示例 A：vτ / KKτ / τ_ta / S（两种强度值）/ N_L / 寿命年数
  ② 示例 B：扭转谱 vτ/KKτ/τ_ta 与弯曲谱 vσ/KKσ
  ③ 单箱退化：v=1 → KK=1 → 等效幅 = 谱最大幅（谱层的恒等元）
  ④ Σn_i < N_D 的过滤规则：只计入 a_i ≥ A_DK 的分箱
  ⑤ D_M 敏感性单调性（0.3 → 1.0 寿命区间）
  ⑥ 恒定比值假设检查（文档 §3.3）
  ⑦ 循环数换算（弯曲按转数、扭转按事件，各自可覆盖）
  ⑧ 不变量：域判定与 N_L 互斥（`inconsistent` 在标准路径不可达）——
     随机扫参验证，防止有人在 Step 7/8 接口上接错

用法：
    cd <repo>/backend && <venv>/python ../tests/test_load_spectrum.py
    cd <repo>/backend && <venv>/python ../tests/test_load_spectrum.py --selfcheck
"""
import math
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "backend"))

from calculators.load_spectrum_calculator import (  # noqa: E402
    DEFAULTS, SpectrumError, allowable_cycles, bin_cycles, composite_safety,
    effective_speed, equivalent_amplitude, evaluate_direction,
    finite_life_strength, spectrum_coefficient, spectrum_shape)

PASS = FAIL = 0
FAILURES = []


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        FAILURES.append(f"{name}{(' — ' + detail) if detail else ''}")


def close(name, got, want, tol=0.01):
    ok = got is not None and abs(got - want) <= abs(want) * tol
    check(name, ok, f"得到 {got!r}，期望 {want!r}（±{tol:.0%}）")


# ============================================================ ① 示例 A（纯扭谱）
def example_a():
    """文档 §5：堆垛机行走机构输出轴，纯扭谱。
    箱: [420,170,260,105,280] N·m，n_i [1.44,1.44,0.96,0.96,2.40]×10⁶，N* = 7.2×10⁶
    文档值：Σ=0.216、vτ=0.826、KKτ=2.01、τ_ta=209、S(320)=1.53、N_L(240)=7.0e5、0.97 年
    """
    tau = [420.0, 170.0, 260.0, 105.0, 280.0]
    cyc = [1.44e6, 1.44e6, 0.96e6, 0.96e6, 2.40e6]
    N_ref = 7.2e6

    sh = spectrum_shape(tau, cyc, q=8.0, N_ref=N_ref)
    close("示例A Σ(n/N*)(τ/τ1)^8", sh["sum_terms"], 0.216, 0.005)
    close("示例A vτ", sh["v"], 0.826, 0.005)
    check("示例A 箱1 = 谱最大幅", sh["index1"] == 0, f"index1={sh['index1']}")
    close("示例A 箱1 贡献占比", sh["terms"][0], 0.2, 0.02)
    close("示例A 箱1 占比/总和（文档：约93%）", sh["terms"][0] / sh["sum_terms"], 0.93, 0.05)

    KK = spectrum_coefficient(sh["v"], 8.0, 0.3)
    close("示例A KKτ(D_M=0.3)", KK, 2.01, 0.01)
    a_eq = equivalent_amplitude(sh["a1"], KK)
    close("示例A τ_ta", a_eq, 209.0, 0.01)

    # 强度值 320 → 无限寿命
    r_inf = evaluate_direction(tau, cyc, q=8.0, A_DK=320.0, N_ref=N_ref)
    check("示例A Σn≥N_D → 全箱计入", r_inf["all_bins"] is True, str(r_inf["bin_rule"]))
    close("示例A S(τ_ADK=320)", r_inf["S"], 1.53, 0.01)
    check("示例A 判无限寿命", r_inf["domain"] == "infinite", r_inf["domain"])
    check("示例A 无限寿命不给 N_L", r_inf["N_L"] is None)

    # 强度值 240 → 有限寿命
    r_fin = evaluate_direction(tau, cyc, q=8.0, A_DK=240.0, N_ref=N_ref)
    close("示例A S(τ_ADK=240)", r_fin["S"], 1.15, 0.02)
    check("示例A 判有限寿命", r_fin["domain"] == "finite", r_fin["domain"])
    close("示例A N_L", r_fin["N_L"], 7.0e5, 0.02)
    close("示例A 寿命年数（7.2e5 事件/年）", r_fin["N_L"] / 7.2e5, 0.97, 0.03)
    # 有限寿命强度 A_NK = (N_D/N_L)^(1/q)·A_DK 应与 τ_ta·S_min 一致（口径自洽）
    close("示例A A_NK = S_min·τ_ta", r_fin["A_NK"], 1.2 * a_eq, 0.02)


# ============================================================ ② 示例 B（弯扭双谱）
def example_b():
    """文档 §6：提升机构输出轴。
    扭转谱 [4.60,3.57,1.07,0.82] kN·m，占比 [.3,.3,.2,.2]，N*=4.8e6
      → vτ=0.874、KKτ=1.94、τ_ta=2.38 kN·m
    弯曲谱 [σ1, 0.23σ1]，占比 [.6,.4]，N*=17e6 → vσ=0.903、KKσ=1.73
    """
    tq = [4.60, 3.57, 1.07, 0.82]
    tc = [1.44e6, 1.44e6, 0.96e6, 0.96e6]          # 占比 × 4.8e6
    sh_t = spectrum_shape(tq, tc, q=8.0, N_ref=4.8e6)
    close("示例B vτ", sh_t["v"], 0.874, 0.005)
    KK_t = spectrum_coefficient(sh_t["v"], 8.0, 0.3)
    close("示例B KKτ", KK_t, 1.94, 0.01)
    close("示例B τ_ta[kN·m]", equivalent_amplitude(sh_t["a1"], KK_t), 2.38, 0.01)

    sb = [1.0, 0.23]                                # σ1 归一化
    bc = [10.2e6, 6.8e6]
    sh_b = spectrum_shape(sb, bc, q=5.0, N_ref=17e6)
    close("示例B vσ", sh_b["v"], 0.903, 0.005)
    KK_b = spectrum_coefficient(sh_b["v"], 5.0, 0.3)
    close("示例B KKσ", KK_b, 1.73, 0.01)
    close("示例B σ_ba = σ1/1.73", equivalent_amplitude(1.0, KK_b), 1 / 1.73, 0.02)
    # 空载箱贡献极小（文档：0.23⁵≈0.06%）
    close("示例B 空载箱贡献占比", sh_b["terms"][1] / sh_b["sum_terms"], 0.0006, 0.5)


# ============================================================ ③ 单箱退化
def degenerate():
    """单箱 + N*=n_i → v=1 → KK=1 → 等效幅 = 谱最大幅（谱层必须有的恒等元）。

    这条也是门 25（单箱谱的复合 S ≡ 现有单工况 SF）在纯算法层的前提。
    """
    for q, adk in ((5.0, 100.0), (8.0, 250.0)):
        r = evaluate_direction([80.0], [1.0e6], q=q, A_DK=adk)
        close(f"单箱 v=1 (q={q:g})", r["v"], 1.0, 1e-12)
        close(f"单箱 KK=1 (q={q:g})", r["KK"], 1.0, 1e-12)
        close(f"单箱 等效幅=最大幅 (q={q:g})", r["a_eq"], 80.0, 1e-12)
    # 多箱但只有一箱有循环数 → 同样退化
    r = evaluate_direction([80.0, 40.0], [1.0e6, 0.0], q=5.0, A_DK=100.0)
    close("只有一箱有循环数 → v=1", r["v"], 1.0, 1e-12)


# ============================================================ ④ Σn < N_D 过滤
def bin_rule():
    """Σn_i < N_D → 只计入 a_i ≥ A_DK 的分箱（文档 §3.3）。"""
    amps = [100.0, 50.0, 10.0]
    cyc = [1e5, 1e5, 1e5]                 # Σ=3e5 < N_D=1e6
    r = evaluate_direction(amps, cyc, q=5.0, A_DK=60.0)
    check("Σn<N_D → bin_rule=auto 且不全计入", r["all_bins"] is False, str(r["bin_rule"]))
    check("过滤后只留 ≥A_DK 的箱", r["bins_included"] == [0], str(r["bins_included"]))
    close("过滤后 v = (1e5/3e5)^(1/5)", r["v"], (1e5 / 3e5) ** 0.2, 1e-9)

    r_all = evaluate_direction(amps, cyc, q=5.0, A_DK=60.0, use_all_bins=True)
    check("显式全箱计入生效", r_all["all_bins"] is True and len(r_all["bins_included"]) == 3)

    # Σn ≥ N_D → 自动全箱（含低于强度者）
    r_big = evaluate_direction([100.0, 50.0], [2e6, 2e6], q=5.0, A_DK=200.0)
    check("Σn≥N_D → 全箱计入（含低于强度）", r_big["all_bins"] is True
          and len(r_big["bins_included"]) == 2, str(r_big["bins_included"]))


# ============================================================ ⑤ D_M 敏感性
def dm_sensitivity():
    """D_M 越大 → KK 越大 → 等效幅越小 → S 越大 → 寿命越长（双档必须单调）。"""
    tau = [420.0, 170.0, 260.0, 105.0, 280.0]
    cyc = [1.44e6, 1.44e6, 0.96e6, 0.96e6, 2.40e6]
    r = evaluate_direction(tau, cyc, q=8.0, A_DK=240.0, N_ref=7.2e6,
                           D_M=0.3, D_M_alt=1.0)
    check("双档结果都在", r["variant"] is not None)
    check("KK(D_M=1.0) > KK(D_M=0.3)", r["variant"]["KK"] > r["KK"],
          f"{r['variant']['KK']:.4f} vs {r['KK']:.4f}")
    check("等效幅(D_M=1.0) < 等效幅(D_M=0.3)", r["variant"]["a_eq"] < r["a_eq"])
    check("S(D_M=1.0) > S(D_M=0.3)", r["variant"]["S"] > r["S"])
    check("寿命(D_M=1.0) > 寿命(D_M=0.3)",
          (r["variant"]["N_L"] or float("inf")) > (r["N_L"] or float("inf")),
          f"{r['variant']['N_L']} vs {r['N_L']}")
    # KK 只依赖 v/q/D_M，与强度值无关
    r2 = evaluate_direction(tau, cyc, q=8.0, A_DK=999.0, N_ref=7.2e6, D_M=0.3)
    close("KK 与 A_DK 无关", r2["KK"], r["KK"], 1e-12)


# ============================================================ ⑥ 恒定比值检查
def ratio_check():
    mean_same = [100.0, 40.5, 61.9, 25.0, 66.7]      # 与 amps 成固定比 4.2
    r = evaluate_direction([420.0, 170.0, 260.0, 105.0, 280.0],
                           [1.44e6] * 5, q=8.0, A_DK=320.0,
                           mean_stresses=mean_same)
    check("比值恒定 → 检查通过", r["ratio_check"]["consistent"] is True,
          f"spread={r['ratio_check']['spread']:.4f}")
    r2 = evaluate_direction([420.0, 170.0, 260.0, 105.0, 280.0],
                            [1.44e6] * 5, q=8.0, A_DK=320.0,
                            mean_stresses=[420.0, 10.0, 260.0, 105.0, 280.0])
    check("比值离散 → 检查不通过", r2["ratio_check"]["consistent"] is False,
          f"spread={r2['ratio_check']['spread']:.4f}")


# ============================================================ ⑦ 循环数换算
def cycles():
    b = {"speed_rpm": 50.0, "time_share": 0.5}
    c = bin_cycles(b, total_hours=1000.0, z_cycles_per_rev=1.0)
    close("弯曲循环 = 60·n·H·z", c["cycles_bending"], 60 * 50 * 500, 1e-12)
    check("无事件数 → 扭转循环为 None", c["cycles_torsion"] is None)

    c2 = bin_cycles({"speed_rpm": 50.0, "event_share": 0.25}, total_events=800.0)
    check("扭转循环 = 事件数（与转数无关）", c2["cycles_torsion"] == 200.0,
          str(c2["cycles_torsion"]))

    c3 = bin_cycles({"speed_rpm": 50.0, "hours": 10.0, "cycles_bending": 123.0,
                     "cycles_torsion": 7.0}, total_hours=1000.0)
    check("直接给循环数优先（覆盖自动值）",
          c3["cycles_bending"] == 123.0 and c3["cycles_torsion"] == 7.0)

    c4 = bin_cycles({"speed_rpm": 50.0, "hours": 10.0}, z_cycles_per_rev=2.0)
    close("z=2 时弯曲循环翻倍", c4["cycles_bending"], 60 * 50 * 10 * 2, 1e-12)

    n_eff = effective_speed([{"speed_rpm": 100.0, "time_share": 0.25},
                             {"speed_rpm": 40.0, "time_share": 0.75}],
                            [{"hours": None}, {"hours": None}])
    close("等效转速（时间占比加权）", n_eff, 100 * 0.25 + 40 * 0.75, 1e-12)
    check("无转速 → 等效转速 None", effective_speed([{"speed_rpm": None}], [{}]) is None)


# ============================================================ ⑧ 不变量 / 守卫
def invariants():
    """域判定与 N_L 互斥：S ≥ S_min ⟺ 无限寿命；S < S_min ⟺ N_L < N_D。
    因此 `inconsistent` 在标准路径**不可达** —— 随机扫参证明它不会被误触发。"""
    rnd = random.Random(20261001)
    bad = []
    for _ in range(400):
        n = rnd.randint(1, 6)
        amps = [rnd.uniform(1.0, 500.0) for _ in range(n)]
        cyc = [rnd.uniform(1e3, 3e6) for _ in range(n)]
        q = rnd.choice([5.0, 8.0])
        adk = rnd.uniform(10.0, 900.0)
        s_min = rnd.choice([1.2, 1.5])
        r = evaluate_direction(amps, cyc, q=q, A_DK=adk, S_min=s_min)
        if r["status"] != "ok":
            continue
        if r["domain"] == "inconsistent":
            bad.append((amps, cyc, q, adk, s_min, r["S"], r["N_L"]))
        elif r["domain"] == "infinite" and not (r["S"] >= s_min):
            bad.append(("infinite-but-S<Smin", r["S"], s_min))
        elif r["domain"] in ("finite", "static"):
            if not (r["N_L"] < DEFAULTS["N_D"]):
                bad.append(("finite-but-N_L>=N_D", r["N_L"]))
    check("400 组随机谱：域判定与 N_L 自洽（无 inconsistent 误触发）", not bad,
          str(bad[:2]))

    # 守卫
    for name, fn in (
        ("长度不一致 → 报错", lambda: spectrum_shape([1.0, 2.0], [1.0], 5.0)),
        ("负循环数 → 报错", lambda: spectrum_shape([1.0], [-1.0], 5.0)),
        ("负指数 → 报错", lambda: spectrum_shape([1.0], [1.0], -1.0)),
        ("N*≤0 → 报错", lambda: evaluate_direction([1.0], [0.0], q=5.0, A_DK=1.0)),
        ("等效幅为 0 → 反推报错", lambda: allowable_cycles(1.0, 0.0, 1.2, 5.0)),
    ):
        try:
            fn()
            check(name, False, "未抛错")
        except SpectrumError:
            check(name, True)
        except Exception as e:  # noqa: BLE001
            check(name, False, f"抛了 {type(e).__name__}: {e}")

    r = evaluate_direction([0.0, 0.0], [1e6, 1e6], q=5.0, A_DK=100.0)
    check("全零幅 → no_load（不伪造）", r["status"] == "no_load" and r["S"] is None)

    # 复合准则：与既有 SF 同式
    close("复合 S（单方向）", composite_safety(0.0, 0.5, 0.0), 2.0, 1e-12)
    close("复合 S（弯扭同时）", composite_safety(0.0, 0.3, 0.4), 1 / 0.5, 1e-12)
    check("复合 S 全零 → inf（无载荷不报假安全）",
          composite_safety(0.0, 0.0, 0.0) == float("inf"))


# ============================================================ 反向自检
def selfcheck():
    """变异自检：把公式故意写错，本门用的**同一套容差判据**必须报红。

    这防的是"金标数字碰巧宽到什么都通过"—— 若某个变异仍被判为通过，
    说明该条断言没有判别力。
    """
    tau = [420.0, 170.0, 260.0, 105.0, 280.0]
    cyc = [1.44e6, 1.44e6, 0.96e6, 0.96e6, 2.40e6]

    def tol_ok(got, want, tol=0.005):
        return got is not None and abs(got - want) <= abs(want) * tol

    # 1) 幅值比写反：(a1/a_i) 而不是 (a_i/a1)
    s_wrong = sum((c / 7.2e6) * (tau[0] / a) ** 8 for a, c in zip(tau, cyc))
    m1 = tol_ok(s_wrong ** (1 / 8), 0.826)
    # 2) qσ/qτ 互换（用 5 代替 8）
    s_q5 = sum((c / 7.2e6) * (a / tau[0]) ** 5 for a, c in zip(tau, cyc))
    m2 = tol_ok(s_q5 ** (1 / 5), 0.826)
    # 3) N* 用错（拿最大箱循环数当 N*）
    s_nref = sum((c / 1.44e6) * (a / tau[0]) ** 8 for a, c in zip(tau, cyc))
    m3 = tol_ok(s_nref ** (1 / 8), 0.826)
    # 4) 漏掉 D_M（D_M=1.0 当作 0.3）
    m4 = tol_ok(spectrum_coefficient(0.826, 8.0, 1.0), 2.01, 0.01)
    # 5) KK 里忘了 −1
    m5 = tol_ok(((1 / 0.826 ** 8) * 0.3) ** (1 / 8) + 1, 2.01, 0.01)
    # 6) 寿命反推漏掉 S_min
    m6 = tol_ok(1e6 * (240.0 / 208.96) ** 8, 7.0e5, 0.02)
    # 7) 单箱退化时 KK 写成 1.1（谱层不再是恒等元）
    m7 = tol_ok(80.0 / 1.1, 80.0, 1e-12)

    mutations = [("幅值比写反", m1), ("qσ/qτ 互换", m2), ("N* 用错", m3),
                 ("漏掉/用错 D_M", m4), ("KK 忘了 −1", m5),
                 ("寿命反推漏掉 S_min", m6), ("单箱 KK≠1", m7)]
    caught = []
    missed = []
    for name, still_ok in mutations:
        (caught if not still_ok else missed).append(name)

    print("门 24 反向自检：把公式写错，本门的容差判据必须报红")
    for name, still_ok in mutations:
        mark = "❌" if still_ok else "✅"
        print(f"  {mark} {name} → {'仍被误判为通过（护栏无效）' if still_ok else '本门报红（判据有效）'}")
    if missed:
        print(f"\n门 24 反向自检失败（{len(caught)}/{len(mutations)}）：{missed}")
        return 1
    print(f"\n门 24 反向自检通过（{len(caught)}/{len(mutations)} 变异均被抓住）")
    return 0


# ============================================================ main
def main():
    if "--selfcheck" in sys.argv:
        return selfcheck()
    for fn in (example_a, example_b, degenerate, bin_rule, dm_sensitivity,
               ratio_check, cycles, invariants):
        fn()
    print(f"[载荷谱 DIN743-4] 检查 {PASS + FAIL} 条 · 失败 {FAIL} 条")
    for f in FAILURES:
        print("  ❌ " + f)
    if FAIL:
        return 1
    print("  ✅ 文档示例 A/B 金标 + 单箱退化 + 分箱规则 + D_M 双档 + 比值检查 + 循环换算 + 域自洽")
    return 0


if __name__ == "__main__":
    sys.exit(main())
