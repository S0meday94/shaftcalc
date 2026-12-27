# services/spectrum.py
"""
载荷谱校核的编排层（DIN 743-4 / Miner-extended）

职责：把「基准工况的一次完整计算」按分箱**比例**复制成多次单工况计算，
在每个关键截面上收集 DIN 743-4 需要的中间量，再交给
`calculators/load_spectrum_calculator.py`（纯算法）做 Step 4~8。

设计纪律（与 P4b/P4c 同源）：
  · **谱层只读**：它只调用既有链路、只读结果，绝不改写载荷/缺口/应力/弯矩任何一处
    → 门 25 断言"单箱谱的复合 S ≡ 现有单工况 SF"逐位一致，就是这条的护栏。
  · 比例口径（Q1）：每箱给 k_torque / k_force / k_axial 三个比例，基准工况 = 1.0。
    扭矩比例作用在功率上（P_i = k_T·P_base·n_i/n_base）→ 该箱扭矩 = k_T×基准扭矩，
    且齿轮力随齿轮扭矩同步缩放（齿轮力 ∝ 它传的扭矩，物理上自洽）。
  · 每箱一套 `CalculatorChain`（计算器有状态，绝不共享）。
  · 强度值（σ_bADK/τ_tADK）：按 Q3 取**谱最大幅值所在箱**的那一套（文档要求"全谱共用"），
    并把各箱 σ_a/σ_m 比值的离散度做成显式检查 + 告警。

本模块只用后端 venv（无 PyQt5）—— 由 tests/test_backend_purity.py 自动校验。
"""

import copy
import io
import contextlib
import time
from typing import Any, Callable, Dict, List, Optional

from calculators.load_spectrum_calculator import (
    DEFAULTS, SpectrumError, bin_cycles, composite_safety, effective_speed,
    evaluate_direction)
from models.load_model import LoadType
from services.pipeline import CalculatorChain, run_core
from services.safety import run_safety_factors
from utils import notify

# 恒定比值假设检查的阈值（与算法层一致；这里只用于生成告警文本）


class SpectrumInputError(SpectrumError):
    """谱输入不完整/口径错误。"""


def _num(v, default=None):
    try:
        if v is None:
            return default
        return float(v)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------- 比例缩放
def scale_params(base: Dict[str, Any], *, k_torque: float, k_force: float,
                 k_axial: float, speed_rpm: Optional[float]) -> Dict[str, Any]:
    """按分箱比例复制一份 params（深拷贝，绝不改基准）。

    扭矩：P_i = P_base · k_T · (n_i/n_base) ⇒ T_i = 9550·P_i/n_i = k_T·T_base
    齿轮：每个齿轮的功率同比缩放 ⇒ 齿轮力 = k_T×基准（齿轮力正比于它传递的扭矩）
    外载：径向/弯矩 × k_F，轴向 × k_Fa
    """
    p = copy.deepcopy(base)
    n_base = _num(base.get("Load_rev")) or 0.0
    n_i = _num(speed_rpm, n_base) or n_base
    ratio = (n_i / n_base) if n_base else 1.0

    p["Load_rev"] = n_i
    p["Load_power"] = _num(base.get("Load_power"), 0.0) * k_torque * ratio

    for g, gb in zip(p.get("gears") or [], base.get("gears") or []):
        pw = getattr(gb, "power", None)
        if pw is not None:
            g.power = float(pw) * k_torque * ratio

    scale = {LoadType.RADIAL: k_force, LoadType.AXIAL: k_axial, LoadType.MOMENT: k_force}
    for ld, lb in zip(p.get("ext_loads") or [], base.get("ext_loads") or []):
        k = scale.get(getattr(lb, "load_type", None), k_force)
        ld.magnitude = float(getattr(lb, "magnitude", 0.0) or 0.0) * k

    # 旧标量键（可能仍被某些读旧口径的路径消费）同步缩放，保证两种表示一致
    for key, k in (("Ext_force_radial", k_force), ("Ext_force_axial", k_axial),
                   ("Ext_bending", k_force)):
        if key in base:
            p[key] = _num(base.get(key), 0.0) * k

    # 上一次运行留下的派生键一律清掉，避免"比例缩放"被旧中间量污染
    for k in list(p.keys()):
        if k in ("torque_elements", "torque_split", "gears_info", "safety_factors",
                 "shaft_section_properties", "diagrams"):
            p.pop(k, None)
    return p


def _closest_stress(stress_results: List[Dict[str, Any]], position: float) -> Optional[Dict[str, Any]]:
    """按位置取最近截面的应力结果（与 services/safety.py 同一口径：最小 |Δ位置|）。"""
    best, best_d = None, float("inf")
    for s in stress_results:
        try:
            d = abs(float(s.get("position", 0.0)) - position)
        except (TypeError, ValueError):
            continue
        if d < best_d:
            best, best_d = s, d
    return best


@contextlib.contextmanager
def _quiet():
    """逐箱重跑会把计算层的 debug 打印重复 N+1 遍 → 谱层只关心结果，静音。

    请求自身的那一次计算不受影响（那是在 services.pipeline/service 层跑的）。
    """
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        yield


# ---------------------------------------------------------------- 主流程
def run_spectrum(make_base_params: Callable[[], Dict[str, Any]],
                 spectrum: Dict[str, Any],
                 warning_sink: Optional[Callable[[str], None]] = None) -> Dict[str, Any]:
    """执行载荷谱校核。

    make_base_params : 返回**全新的**基准工况 params（由 API 层提供 build_params(req)）
    spectrum         : {"bins": [...], "options": {...}}（已 model_dump 的普通 dict）
    """
    t0 = time.perf_counter()
    warnings: List[str] = []

    def warn(msg: str) -> None:
        warnings.append(msg)
        if warning_sink:
            warning_sink(msg)

    bins: List[Dict[str, Any]] = list(spectrum.get("bins") or [])
    opt: Dict[str, Any] = dict(spectrum.get("options") or {})
    if not bins:
        raise SpectrumInputError("载荷谱为空：至少需要 1 个分箱", field="spectrum.bins")

    N_D = _num(opt.get("N_D"), DEFAULTS["N_D"])
    N_S = _num(opt.get("N_S"), DEFAULTS["N_S"])
    q_sigma = _num(opt.get("q_sigma"), DEFAULTS["q_sigma"])
    q_tau = _num(opt.get("q_tau"), DEFAULTS["q_tau"])
    D_M = _num(opt.get("D_M"), DEFAULTS["D_M"])
    D_M_alt = _num(opt.get("D_M_alt"), None)
    if D_M_alt is None:
        D_M_alt = DEFAULTS["D_M_alt"]
    S_min = _num(opt.get("S_min"), DEFAULTS["S_min"])
    z_rev = _num(opt.get("z_cycles_per_rev"), 1.0)
    total_hours = _num(opt.get("total_hours"), None)
    total_events = _num(opt.get("total_events"), None)
    use_all_bins = opt.get("use_all_bins", None)

    # ---- 0) 基准工况参数先取：分箱的转速缺省值 = 基准转速，
    #         而循环数换算（弯曲 60·n·H·z）必须有转速 —— 漏了这步会让"转速留空"
    #         的分箱整个弯曲谱算不出（实测：5 箱全被跳过，只剩扭转谱）。
    base = make_base_params()
    n_base = _num(base.get("Load_rev"), 0.0) or 0.0
    t_base = (9550.0 * _num(base.get("Load_power"), 0.0) / n_base) if n_base else None

    # ---- 1) 循环数换算（Q2：自动算 + 允许显式覆盖）------------------------
    bin_rows: List[Dict[str, Any]] = []
    for i, b in enumerate(bins):
        n_i = _num(b.get("speed_rpm"), None) or n_base      # ← 留空 = 继承基准转速
        cv = bin_cycles(
            {"speed_rpm": n_i,
             "time_share": _num(b.get("time_share"), None),
             "event_share": _num(b.get("event_share"), None),
             "hours": _num(b.get("hours"), None),
             "events": _num(b.get("events"), None),
             "cycles_bending": _num(b.get("cycles_bending"), None),
             "cycles_torsion": _num(b.get("cycles_torsion"), None)},
            total_hours=total_hours, total_events=total_events, z_cycles_per_rev=z_rev)
        bin_rows.append({
            "index": i,
            "label": b.get("label") or f"箱{i + 1}",
            "trigger": b.get("trigger") or "",
            "k_torque": _num(b.get("k_torque"), 1.0),
            "k_force": _num(b.get("k_force"), 1.0),
            "k_axial": _num(b.get("k_axial"), 1.0),
            "speed_rpm": n_i,
            "speed_inherited": b.get("speed_rpm") in (None, "", 0),
            **cv,
        })

    miss_b = [r["label"] for r in bin_rows if not r["cycles_bending"]]
    miss_t = [r["label"] for r in bin_rows if not r["cycles_torsion"]]
    if miss_b:
        warn("【载荷谱缺输入】以下分箱算不出**弯曲循环数**（缺转速或运行小时，也没直接填）："
             + "、".join(miss_b) + " —— 弯曲谱本次不参与判定。可填「转速 + 时间占比」"
             "（需给设计寿命总运行小时）或直接填弯曲循环数。")
    if miss_t:
        warn("【载荷谱缺输入】以下分箱算不出**扭转循环数**（扭转循环与转数无关，"
             "必须有事件数：填「事件占比 + 设计寿命总事件数」或直接填事件数）："
             + "、".join(miss_t) + " —— 扭转谱本次不参与判定。")

    # ---- 2) 逐箱跑一次既有链路（谱层只读；base 已在步骤 0 取好）----------
    base_chain = CalculatorChain()
    with _quiet():
        base_out, _ = run_core(make_base_params(), chain=base_chain)
        # 缺口接线由 run_safety_factors 内部完成（先 set_axis_geometry 再 apply；
        # 旧代码在它之前先 apply 一次，轴段几何还是空 → 必然失败并只打印）
        base_safety = run_safety_factors(
            params=base_out, notch_data=base_out,
            notch_calculator=base_chain.notch_calculator,
            stress_calculator=base_chain.stress_calculator,
            shaft_calculator=base_chain.shaft_calculator)
    if not base_safety:
        raise SpectrumInputError("基准工况没有产生任何校核截面（疲劳校核为空）"
                                 " —— 请先声明连接元件（键/花键）", field="notch.connections")

    sections = sorted(base_safety.items(), key=lambda kv: float(kv[1].get("position") or 0.0))

    per_bin_stress: Dict[str, List[Dict[str, Any]]] = {k: [] for k, _ in sections}
    per_bin_strength: Dict[str, List[Dict[str, Any]]] = {k: [] for k, _ in sections}

    for row in bin_rows:
        p_i = scale_params(base, k_torque=row["k_torque"], k_force=row["k_force"],
                           k_axial=row["k_axial"], speed_rpm=row["speed_rpm"])
        chain_i = CalculatorChain()
        try:
            notify.set_error_handler(None)
            with _quiet():
                params_i, chain_i = run_core(p_i, chain=chain_i)
                safety_i = run_safety_factors(
                    params=params_i, notch_data=params_i,
                    notch_calculator=chain_i.notch_calculator,
                    stress_calculator=chain_i.stress_calculator,
                    shaft_calculator=chain_i.shaft_calculator)
                stresses = list(chain_i.stress_calculator.get_stress_results() or [])
        except Exception as e:  # noqa: BLE001
            raise SpectrumInputError(
                f"分箱「{row['label']}」计算失败：{type(e).__name__}: {e}",
                field="spectrum.bins") from e

        row["torque_Nm"] = (t_base * row["k_torque"]) if t_base is not None else None
        for key, data in sections:
            pos = float(data.get("position") or 0.0)
            st = _closest_stress(stresses, pos)
            entry = {
                "sigma_ba": _num(st.get("sigma_ba")) if st else None,
                "tau_ta": _num(st.get("tau_ta")) if st else None,
                "sigma_mv": _num(st.get("sigma_mv")) if st else None,
                "tau_mv": _num(st.get("tau_mv")) if st else None,
                "sigma_zda": _num(st.get("sigma_zda")) if st else None,
            }
            strength = {
                "sigma_bADK": _num(safety_i.get(key, {}).get("sigma_bADK")),
                "tau_tADK": _num(safety_i.get(key, {}).get("tau_tADK")),
                "sigma_zdADK": _num(safety_i.get(key, {}).get("sigma_zdADK")),
                "SF": safety_i.get(key, {}).get("SF"),
                "SB": safety_i.get(key, {}).get("SB"),
            }
            per_bin_stress[key].append(entry)
            per_bin_strength[key].append(strength)

    # ---- 3) 逐截面做 Step 4~8 -------------------------------------------
    out_sections: List[Dict[str, Any]] = []
    for key, data in sections:
        pos = float(data.get("position") or 0.0)
        sec = {
            "key": key,
            "position": pos,
            "diameter": _num(data.get("diameter")),
            "per_bin": per_bin_stress[key],
            "strength_per_bin": per_bin_strength[key],
        }

        def _prep(direction: str):
            """挑出该方向的幅值/循环/平均值，并定出"谱最大箱"。"""
            if direction == "bending":
                amps = [(e["sigma_ba"] or 0.0) for e in per_bin_stress[key]]
                cyc = [(r["cycles_bending"] or 0.0) for r in bin_rows]
                means = [(e["sigma_mv"] or 0.0) for e in per_bin_stress[key]]
                strength_key = "sigma_bADK"
                q = q_sigma
            else:
                amps = [(e["tau_ta"] or 0.0) for e in per_bin_stress[key]]
                cyc = [(r["cycles_torsion"] or 0.0) for r in bin_rows]
                means = [(e["tau_mv"] or 0.0) for e in per_bin_stress[key]]
                strength_key = "tau_tADK"
                q = q_tau
            if not any(amps) or not any(cyc):
                return None
            i1 = max(range(len(amps)), key=lambda i: amps[i])
            return {"amps": amps, "cyc": cyc, "means": means, "q": q, "i1": i1,
                    "strength_key": strength_key}

        for direction, label in (("bending", "弯曲"), ("torsion", "扭转")):
            prep = _prep(direction)
            if prep is None:
                sec[direction] = {
                    "label": label, "status": "no_load",
                    "note": ("该方向没有可用的应力幅或循环数 —— 不成谱"
                             + ("" if direction == "bending" else "（检查是否声明了键连接与事件数）")),
                }
                sec[direction]["q"] = q_sigma if direction == "bending" else q_tau
                continue
            A_DK = _num(per_bin_strength[key][prep["i1"]].get(prep["strength_key"]))
            if not A_DK:
                sec[direction] = {"label": label, "status": "no_strength",
                                  "note": "该截面取不到疲劳强度值（DIN 743-1 未给出）"}
                continue
            res = evaluate_direction(
                prep["amps"], prep["cyc"], q=prep["q"], A_DK=A_DK,
                D_M=D_M, D_M_alt=D_M_alt, S_min=S_min, N_D=N_D, N_S=N_S,
                use_all_bins=use_all_bins, mean_stresses=prep["means"], label=label)
            res["ref_bin"] = prep["i1"]
            res["ref_bin_label"] = bin_rows[prep["i1"]]["label"]
            sec[direction] = res

        # ---- 复合（DIN 743-1 准则，与既有 _calculate_safety_factors_common 同式）----
        # 关键：某一方向"无载荷"时该项按 0 计入（而不是整体不给值）——
        # 这样单箱退化时复合 S **逐位等于**现有单工况 SF（门 25），纯扭/纯弯截面也一样。
        b, t = sec.get("bending"), sec.get("torsion")
        b_ok = bool(b and b.get("status") == "ok")
        t_ok = bool(t and t.get("status") == "ok")
        bb = (b or {}) if b_ok else {}
        tt = (t or {}) if t_ok else {}
        # 一律给值（含"两个方向都无载荷"的零应力截面）—— 与既有 SF 的 inf 口径一致，
        # 否则"没算"与"无穷安全"就分不开了（门 25 实测就是这几处不一致）。
        A_b = _num(bb.get("A_DK")) or 0.0
        A_t = _num(tt.get("A_DK")) or 0.0
        ref = bb.get("ref_bin") if b_ok else (tt.get("ref_bin") if t_ok else 0)
        A_zd = _num(per_bin_strength[key][ref or 0].get("sigma_zdADK"))
        zd_max = max((e["sigma_zda"] or 0.0) for e in per_bin_stress[key])
        term_zd = (zd_max / A_zd) if (A_zd and zd_max) else 0.0
        term_b = (_num(bb.get("a_eq"), 0.0) / A_b) if (b_ok and A_b) else 0.0
        term_t = (_num(tt.get("a_eq"), 0.0) / A_t) if (t_ok and A_t) else 0.0
        alt_b = (_num((bb.get("variant") or {}).get("a_eq"), term_b * A_b) / A_b) \
            if (b_ok and A_b) else term_b
        alt_t = (_num((tt.get("variant") or {}).get("a_eq"), term_t * A_t) / A_t) \
            if (t_ok and A_t) else term_t
        comp = {
            "terms": {"sigma_zd_a_max": zd_max, "sigma_zdADK": A_zd,
                      "term_zd": term_zd, "term_b": term_b, "term_tau": term_t},
            "terms_alt": {"term_b": alt_b, "term_tau": alt_t},
            "S": composite_safety(term_zd, term_b, term_t),
            "S_alt": composite_safety(term_zd, alt_b, alt_t),
            "directions": {"bending": b_ok, "torsion": t_ok},
            "formula": "S = 1/√((σ_zd,a/A_zdDK + σ_ba/A_bDK)² + (τ_ta/A_tDK)²)（等效损伤幅代入）",
        }
        comp["domain"] = "infinite" if comp["S"] >= S_min else "finite"
        if not b_ok and not t_ok:
            comp["note"] = "该截面两个方向都无载荷（零应力）→ S = inf，与既有 SF 口径一致"
        elif not b_ok:
            comp["note"] = "纯扭截面（弯曲应力幅为 0）—— 复合判定等同扭转"
        elif not t_ok:
            comp["note"] = "纯弯截面（扭转应力幅为 0）—— 复合判定等同弯曲"
        else:
            comp["note"] = ("复合安全系数 S = %.4g %s S_min = %g"
                            % (comp["S"], "≥" if comp["S"] >= S_min else "<", S_min))
        sec["composite"] = comp

        # ---- 寿命指标（弯曲=运行小时 / 扭转=事件次数，取先到者）----
        life: Dict[str, Any] = {"bending_hours": None, "torsion_events": None,
                                "governing": None, "note": ""}
        n_eff = effective_speed(
            [{"speed_rpm": r["speed_rpm"], "time_share": _num(r.get("time_share"), None)}
             for r in bin_rows], bin_rows)
        if b and b.get("status") == "ok" and b.get("N_L") and n_eff:
            life["bending_hours"] = b["N_L"] / (60.0 * n_eff * z_rev)
            life["n_eff"] = n_eff
        if t and t.get("status") == "ok" and t.get("N_L"):
            life["torsion_events"] = t["N_L"]
        h_b, ev_t = life["bending_hours"], life["torsion_events"]
        if h_b is not None and ev_t is not None:
            if total_events and total_hours:
                ev_per_h = total_events / total_hours
                h_t = ev_t / ev_per_h if ev_per_h else None
                life["torsion_hours_equiv"] = h_t
                life["events_per_hour"] = ev_per_h
                if h_t is not None:
                    life["governing"] = "bending" if h_b <= h_t else "torsion"
                    life["note"] = ("弯曲 %.4g 运行小时 vs 扭转折算 %.4g 小时 "
                                    "→ 以%s先到为准" % (h_b, h_t, "弯曲" if h_b <= h_t else "扭转"))
            else:
                life["note"] = ("弯曲 %.4g 小时、扭转 %.4g 次 —— 两者单位不同，"
                                "要比较需给出设计寿命的总运行小时与总事件数（用于事件率换算）"
                                % (h_b, ev_t))
        elif h_b is not None:
            life["governing"] = "bending"
            life["note"] = "只有弯曲方向给出有限寿命（%.4g 运行小时）" % h_b
        elif ev_t is not None:
            life["governing"] = "torsion"
            life["note"] = "只有扭转方向给出有限寿命（%.4g 次事件）" % ev_t
        else:
            life["note"] = "两个方向都落在无限寿命域（无有限寿命指标）"
        sec["life"] = life

        # ---- 告警（假设检查 / 域越界）----
        for direction in ("bending", "torsion"):
            d = sec.get(direction)
            if not d:
                continue
            rc = d.get("ratio_check")
            if rc and not rc["consistent"]:
                warn("【恒定比值假设】截面 %s（%g mm）%s方向：各分箱 σ_a/σ_m 比值相对离散 "
                     "%.1f%%（>%.0f%%）—— DIN 743-4 假定该比值恒定，请核对"
                     "（典型原因：扭矩与外力的比例在各箱不一致）"
                     % (key, pos, d.get("label", direction), rc["spread"] * 100,
                        rc["tol"] * 100))
            if d.get("domain") == "static":
                warn("【载荷谱】截面 %s（%g mm）%s方向：N_L = %.4g < 10³，已进入**准静态域**"
                     " —— 本方法不再适用，应改按 DIN 743-2 静强度/低周校核"
                     % (key, pos, d.get("label", direction), d["N_L"]))
            if d.get("variant") and d["variant"].get("domain") == "static":
                warn("【载荷谱】截面 %s（%g mm）%s方向：D_M = %g 档也进入准静态域"
                     % (key, pos, d.get("label", direction), d["variant"]["D_M"]))
        out_sections.append(sec)

    if not out_sections:
        warn("【载荷谱】没有可校核的截面：谱层只能对「已声明的连接元件」出结果，"
             "请先在「连接与缺口」步声明键/花键。")

    elapsed = (time.perf_counter() - t0) * 1000.0
    return {
        "enabled": True,
        "bins": bin_rows,
        "sections": out_sections,
        "options": {
            "N_D": N_D, "N_S": N_S, "q_sigma": q_sigma, "q_tau": q_tau,
            "D_M": D_M, "D_M_alt": D_M_alt, "S_min": S_min,
            "z_cycles_per_rev": z_rev, "total_hours": total_hours,
            "total_events": total_events, "use_all_bins": use_all_bins,
        },
        "warnings": warnings,
        "meta": {
            "bin_count": len(bin_rows),
            "section_count": len(out_sections),
            "cores_run": len(bin_rows) + 1,
            "elapsed_ms": round(elapsed, 3),
        },
    }
