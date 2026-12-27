# calculators/load_spectrum_calculator.py
"""
DIN 743-4 载荷谱 → 等效损伤应力幅 → 有限寿命校核（Miner-extended）

依据：`raw/载荷谱编制与DIN743-4有限寿命校核模板_20261001.docx`（V1.0）
  方法核心：用一个「等效损伤应力幅」替代整条多级载荷谱 —— 该幅值在寿命期内
  造成的总损伤与原谱相同，**并计入低于疲劳强度 σ_ADK 的应力份额**（Miner-extended）。
  方法不考虑载荷顺序效应。

本模块是**纯算法层**（不 import 任何项目内模块、不读文件、不碰状态）：
  输入 = 逐分箱的应力幅/循环数 + 强度值；输出 = v / KK / 等效幅 / S / N_L / 寿命。
  这样它既能在后端被调用，也能被 tests/test_load_spectrum.py 直接喂「文档示例」的数字做金标。

弯扭是两套独立的循环体系（文档 §2，最容易做错的一点）：
  弯曲：旋转轴 + 空间固定方向外力 → 每转 1 次；循环数 = 60·n·H·z；指数 qσ = 5；寿命指标 = 运行小时
  扭转：只与加载事件有关（启停/升降/制动）→ 与转数无关；指数 qτ = 8；寿命指标 = 事件次数

链路（文档 §4 Step 4~8）：
  Step 4  v  = [ Σ (n_i/N*)·(a_i/a_1)^q ]^(1/q)
  Step 5  KK = [ (1/v^q − 1)·D_M ]^(1/q) + 1
  Step 6  a_eq = a_1 / KK
  Step 7  S = A_DK/a_eq（疲劳强度域）；有限寿命域 S = A_NK/a_eq，A_NK = (N_D/N_L)^(1/q)·A_DK
  Step 8  N_L = N_D·[A_DK/(S_min·a_eq)]^q，校验 10³ ≤ N_L ≤ 10⁶
"""

from typing import Any, Dict, List, Optional, Sequence, Tuple

# ---------------------------------------------------------------- 缺省常数
DEFAULTS: Dict[str, float] = {
    "N_D": 1.0e6,      # 耐久极限循环数（Wöhler 拐点）
    "N_S": 1.0e3,      # 疲劳强度域下限（准静态域上限）
    "q_sigma": 5.0,    # 弯曲 Wöhler 指数（缺口圆棒缺省值）
    "q_tau": 8.0,      # 扭转 Wöhler 指数（缺口圆棒缺省值）
    "D_M": 0.3,        # Miner 和极限修正系数（推荐值）
    "D_M_alt": 1.0,    # 双档上限（文档建议同时给出）
    "S_min": 1.2,      # 方法要求的最小安全系数
}

# 恒定比值假设检查的阈值（相对离散度超过即告警；文档 §3.3 要求核对）
RATIO_SPREAD_TOL = 0.05


class SpectrumError(ValueError):
    """载荷谱输入/口径错误（带字段名，供 API 转成结构化错误）。"""

    def __init__(self, message: str, field: str = "spectrum"):
        super().__init__(message)
        self.field = field
        self.message = message


# ============================================================ 单步公式
def spectrum_shape(amplitudes: Sequence[float], cycles: Sequence[float],
                   q: float, threshold: Optional[float] = None,
                   N_ref: Optional[float] = None) -> Dict[str, Any]:
    """Step 4：载荷谱形状 v 与各分箱的贡献项 (n_i/N*)·(a_i/a_1)^q。

    threshold 给定时只计入 a_i ≥ threshold 的分箱（文档 §3.3：Σn_i < N_D 时
    只计入高于疲劳强度的分箱）；缺省全箱计入。
    N_ref 为参考循环数 N*（缺省 = Σn_i，即文档"同一张谱统一 N*"的通常取法）。
    """
    if len(amplitudes) != len(cycles):
        raise SpectrumError("应力幅与循环数长度不一致")
    if q <= 0:
        raise SpectrumError("Wöhler 指数必须为正")

    amps = [float(a) for a in amplitudes]
    cyc = [float(c) for c in cycles]
    if any(a < 0 for a in amps) or any(c < 0 for c in cyc):
        raise SpectrumError("应力幅与循环数不得为负")
    if not amps or max(amps) <= 0:
        return {"v": None, "a1": 0.0, "index1": None, "terms": [], "included": [],
                "empty": True, "reason": "全谱应力幅为 0（无载荷）"}

    i1 = max(range(len(amps)), key=lambda i: amps[i])
    a1 = amps[i1]
    n_sum = float(sum(cyc))
    N_star = float(N_ref) if N_ref else n_sum
    if N_star <= 0:
        return {"v": None, "a1": a1, "index1": i1, "terms": [], "included": [],
                "empty": True, "reason": f"参考循环数 N* 必须为正（得到 {N_star:g}）"}

    included = [i for i in range(len(amps))
                if cyc[i] > 0 and (threshold is None or amps[i] >= threshold)]
    terms = [(cyc[i] / N_star) * (amps[i] / a1) ** q for i in included]
    s = float(sum(terms))
    if s <= 0:
        return {"v": None, "a1": a1, "index1": i1, "terms": terms, "included": included,
                "empty": True, "reason": "计入的分箱循环数全为 0"}
    return {"v": s ** (1.0 / q), "a1": a1, "index1": i1, "terms": terms,
            "included": included, "empty": False, "sum_terms": s}


def spectrum_coefficient(v: float, q: float, D_M: float) -> float:
    """Step 5：谱系数 KK = [(1/v^q − 1)·D_M]^(1/q) + 1。

    v ≤ 1 恒成立（它是各项比值 a_i/a_1 ≤ 1 的加权幂平均），因此括号内非负。
    若用户给了比 Σn 更小的 N*（口径异常）导致 v > 1，则括号为负 —— 此时
    不再"反向放大"谱幅，取 KK = 1（保守：等效幅等于谱最大幅）。
    """
    if v is None or v <= 0:
        raise SpectrumError("谱形状 v 无效（无法计算谱系数）")
    inner = (1.0 / v ** q - 1.0) * float(D_M)
    if inner <= 0:
        return 1.0
    return inner ** (1.0 / q) + 1.0


def equivalent_amplitude(a1: float, KK: float) -> float:
    """Step 6：等效损伤应力幅 = 谱最大幅 / KK。"""
    if KK <= 0:
        raise SpectrumError("谱系数 KK 必须为正")
    return float(a1) / KK


def finite_life_strength(A_DK: float, N_L: float, q: float,
                         N_D: float = DEFAULTS["N_D"]) -> float:
    """Step 7：有限寿命强度 A_NK = (N_D/N_L)^(1/q) · A_DK。"""
    if N_L <= 0:
        raise SpectrumError("循环数必须为正")
    return (N_D / N_L) ** (1.0 / q) * A_DK


def allowable_cycles(A_DK: float, a_eq: float, S_min: float, q: float,
                     N_D: float = DEFAULTS["N_D"]) -> float:
    """Step 8：许用循环数反推 N_L = N_D·[A_DK/(S_min·a_eq)]^q。

    注意（文档口径）：反推出的是 **S 正好降到 S_min 时**的循环数，不是 S = 1。
    """
    if a_eq <= 0:
        raise SpectrumError("等效应力幅必须为正")
    return N_D * (A_DK / (S_min * a_eq)) ** q


def composite_safety(term_zd: float, term_b: float, term_tau: float) -> float:
    """DIN 743-1 弯扭（拉压）复合准则，与既有 `_calculate_safety_factors_common` 同式：

        S = 1 / sqrt( (σ_zd,a/A_zdDK + σ_ba/A_bDK)² + (τ_ta/A_tDK)² )
    """
    root = ((term_zd + term_b) ** 2 + term_tau ** 2) ** 0.5
    return float("inf") if root <= 0 else 1.0 / root


# ============================================================ 单方向完整链路
def evaluate_direction(amplitudes: Sequence[float], cycles: Sequence[float], *,
                       q: float, A_DK: float, D_M: float = DEFAULTS["D_M"],
                       D_M_alt: float = DEFAULTS["D_M_alt"],
                       S_min: float = DEFAULTS["S_min"],
                       N_D: float = DEFAULTS["N_D"],
                       N_S: float = DEFAULTS["N_S"],
                       N_ref: Optional[float] = None,
                       use_all_bins: Optional[bool] = None,
                       mean_stresses: Optional[Sequence[float]] = None,
                       label: str = "") -> Dict[str, Any]:
    """一个方向（弯曲或扭转）的 Step 4~8 全链路。

    N_ref     : 参考循环数 N*（缺省 = Σn_i，符合文档"同一张谱统一 N*"口径）
    use_all_bins: None → 按 Σn_i ≥ N_D 自动判定；True/False → 用户显式指定
    """
    amps = [float(a) for a in amplitudes]
    cyc = [float(c) for c in cycles]
    n_sum = float(sum(cyc))
    N_star = float(N_ref) if N_ref else n_sum
    if N_star <= 0:
        raise SpectrumError(f"{label}：参考循环数 N* 必须为正（Σn_i = {n_sum:g}）")

    if use_all_bins is None:
        use_all = n_sum >= N_D
        rule = "auto"
    else:
        use_all = bool(use_all_bins)
        rule = "explicit"
    threshold = None if use_all else A_DK

    shape = spectrum_shape(amps, cyc, q, threshold=threshold, N_ref=N_star)
    out: Dict[str, Any] = {
        "label": label, "q": q, "A_DK": A_DK,
        "n_sum": n_sum, "N_ref": N_star,
        "bins_included": shape["included"],
        "all_bins": use_all, "bin_rule": rule,
        "threshold": threshold,
        "terms": shape["terms"],
    }

    if shape["empty"]:
        out.update({
            "status": "no_load", "v": None, "KK": None, "a1": shape["a1"],
            "a_eq": None, "S": None, "domain": "no_load", "N_L": None,
            "note": shape.get("reason", "无有效载荷"),
        })
        return out

    a1 = shape["a1"]
    v = shape["v"]

    def _variant(DM: float) -> Dict[str, Any]:
        KK = spectrum_coefficient(v, q, DM)
        a_eq = equivalent_amplitude(a1, KK)
        S = A_DK / a_eq if a_eq > 0 else float("inf")
        res: Dict[str, Any] = {"D_M": DM, "KK": KK, "a_eq": a_eq, "S": S,
                               "domain": "infinite" if S >= S_min else "finite",
                               "N_L": None, "A_NK": None}
        if res["domain"] == "finite":
            N_L = allowable_cycles(A_DK, a_eq, S_min, q, N_D)
            res["N_L"] = N_L
            res["A_NK"] = finite_life_strength(A_DK, N_L, q, N_D)
            if N_L < N_S:
                res["domain"] = "static"          # 准静态域：改按 DIN 743-2 静强度校核
            elif N_L > N_D:
                # 与"用 A_DK 判定应属无限寿命"自相矛盾 —— 不静默硬算
                res["domain"] = "inconsistent"
        if res["domain"] == "infinite":
            res["note"] = f"S = {S:.3f} ≥ S_min = {S_min:g} → 疲劳强度域（无限寿命）"
        elif res["domain"] == "finite":
            res["note"] = (f"S = {S:.3f} < S_min，反推 N_L = {res['N_L']:.4g} 次 "
                           f"（在 10³~10⁶ 适用域内）")
        elif res["domain"] == "static":
            res["note"] = (f"N_L = {res['N_L']:.4g} < 10³ → 进入准静态域，"
                           f"应改按 DIN 743-2 静强度/低周校核")
        else:
            res["note"] = (f"N_L = {res['N_L']:.4g} > 10⁶ 却按 A_DK 判定为有限寿命 "
                           f"—— 口径自相矛盾（请检查 σ_m/σ_a 比值与强度值）")
        return res

    main = _variant(D_M)
    alt = _variant(D_M_alt) if D_M_alt is not None and abs(D_M_alt - D_M) > 1e-12 else None

    out.update({
        "status": "ok", "v": v, "a1": a1,
        "KK": main["KK"], "a_eq": main["a_eq"], "S": main["S"],
        "domain": main["domain"], "N_L": main["N_L"], "A_NK": main["A_NK"],
        "note": main["note"], "D_M": main["D_M"],
        "variant": alt,
    })

    # 恒定比值假设检查（文档 §3.3）：各分箱 σ_a/σ_m（或 τ_a/τ_m）应近似恒定
    if mean_stresses is not None and len(mean_stresses) == len(amps):
        ratios = []
        for i, (a, m) in enumerate(zip(amps, mean_stresses)):
            m = abs(float(m))
            if m > 0:
                ratios.append({"bin": i, "amplitude": a, "mean": m, "ratio": a / m})
        if len(ratios) >= 2:
            vals = [r["ratio"] for r in ratios]
            lo, hi = min(vals), max(vals)
            mid = sum(vals) / len(vals)
            spread = (hi - lo) / mid if mid > 0 else 0.0
            out["ratio_check"] = {
                "items": ratios, "min": lo, "max": hi, "mean": mid,
                "spread": spread, "tol": RATIO_SPREAD_TOL,
                "consistent": spread <= RATIO_SPREAD_TOL,
            }
    return out


# ============================================================ 循环数换算
def bin_cycles(bin_data: Dict[str, Any], *, total_hours: Optional[float] = None,
               total_events: Optional[float] = None,
               z_cycles_per_rev: float = 1.0) -> Dict[str, Any]:
    """由分箱字段换算出 弯曲循环数 / 扭转循环数 / 运行小时 / 事件数。

    弯曲：n_i,σ = 60·n_i·H_i·z（旋转轴 + 空间固定方向外力，z = 1/转）
    扭转：n_i,τ = 事件数（与转数无关）
    直接给了 cycles_bending / cycles_torsion 时以它为准（实测/雨流计数数据）。
    """
    n_rpm = bin_data.get("speed_rpm")
    hours = bin_data.get("hours")
    if hours is None and bin_data.get("time_share") is not None and total_hours is not None:
        hours = float(bin_data["time_share"]) * float(total_hours)

    events = bin_data.get("events")
    if events is None and bin_data.get("event_share") is not None and total_events is not None:
        events = float(bin_data["event_share"]) * float(total_events)

    cycles_b = bin_data.get("cycles_bending")
    if cycles_b is None:
        if hours is not None and n_rpm:
            cycles_b = 60.0 * float(n_rpm) * float(hours) * float(z_cycles_per_rev)

    cycles_t = bin_data.get("cycles_torsion")
    if cycles_t is None:
        cycles_t = events

    return {"hours": hours, "events": events,
            "cycles_bending": cycles_b, "cycles_torsion": cycles_t}


def effective_speed(bins: Sequence[Dict[str, Any]], per_bin: Sequence[Dict[str, Any]]) -> Optional[float]:
    """等效转速 n_eff：按运行小时（无则按时间占比）加权平均 —— 用于弯曲寿命换算。"""
    num = den = 0.0
    for b, c in zip(bins, per_bin):
        n = b.get("speed_rpm")
        w = c.get("hours") if c.get("hours") is not None else b.get("time_share")
        if n and w:
            num += float(n) * float(w)
            den += float(w)
    return (num / den) if den > 0 else None
