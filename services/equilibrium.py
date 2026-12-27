# services/equilibrium.py
"""独立力学平衡诊断（SC-007 / P1-02）

目的：不依赖计算链内部实现，**从支反力/轴承轴向力/扭矩/挠度这些"结果量"与输入载荷
重新核对平衡**，把每个检查的残差交给计算诊断（services.diagnostics）。任何关键中间量
被改坏（截断、单位错、漏叠加）都会在这里表现为残差超差 → ERROR → partial。

检查项（每项独立容差，不共用同一阈值）：
  · EQUILIBRIUM_FORCE_XY   xy 平面径向力平衡（支反力 + 齿轮径向力 + 外部径向力 = 0）
  · EQUILIBRIUM_FORCE_XZ   xz 平面径向力平衡（支反力 + 齿轮切向力 = 0）
  · EQUILIBRIUM_AXIAL      轴向力平衡（Fa_DE + Fa_NDE + 齿轮轴向力 + 外部轴向力 = 0）
  · EQUILIBRIUM_MOMENT_XY  xy 平面弯矩平衡（对 A 支点取矩；含齿轮轴向力弯矩与外部弯矩）
  · EQUILIBRIUM_MOMENT_XZ  xz 平面弯矩平衡
  · EQUILIBRIUM_TORQUE     扭矩：扭矩图最大值 == torque_value；torque_value 与 9550·P/n 一致
  · EQUILIBRIUM_DEFLECTION_BC  挠度边界条件：两支承点处的挠度应 ≈ 0

口径说明（重要）：
  · `_arm()` = 对 A 支点的**带符号力臂** (x − x_a)（严格静力口径）。
    2026-12-27 用户裁定：calculators/bending_calculator.py::calc_point_load_reactions
    的外伸段已由「镜像力臂」改为严格静力（R_B·L = F·(x_f − x_A)），本诊断随之统一。
    跨内载荷的力臂仍为 x − x_A（与旧口径一致），故无外伸载荷的工况残差逐位不变。
  · torque_value 用工程常数 9550 换算（9550·P/n），与精确 30/π·1000 = 9549.2966 差
    0.0074%，属既有口径，故该检查容差单独放宽到 1e-3。
  · 挠度边界条件用的是 201 点采样曲线的线性插值 —— 采样步长 ~2 mm，残余 ~0.1 μm
    是网格误差而非力学误差，故容差按"最大挠度的 2%"给，而不是 1e-6。
"""
import math

# 每项检查独立容差（相对：|residual| <= tol * scale）
TOLERANCES = {
    "EQUILIBRIUM_FORCE_XY": 1e-6,
    "EQUILIBRIUM_FORCE_XZ": 1e-6,
    "EQUILIBRIUM_AXIAL": 1e-6,
    "EQUILIBRIUM_MOMENT_XY": 1e-6,
    "EQUILIBRIUM_MOMENT_XZ": 1e-6,
    "EQUILIBRIUM_TORQUE": 1e-9,        # 扭矩图最大值 vs torque_value（同一量）
    "EQUILIBRIUM_TORQUE_POWER": 1e-3,  # torque_value vs 9550·P/n（常数口径差 7.4e-5）
    "EQUILIBRIUM_DEFLECTION_BC": 2e-2, # 支承点挠度 / 最大挠度
}

LABELS = {
    "EQUILIBRIUM_FORCE_XY": "xy 平面力平衡",
    "EQUILIBRIUM_FORCE_XZ": "xz 平面力平衡",
    "EQUILIBRIUM_AXIAL": "轴向力平衡",
    "EQUILIBRIUM_MOMENT_XY": "xy 平面弯矩平衡",
    "EQUILIBRIUM_MOMENT_XZ": "xz 平面弯矩平衡",
    "EQUILIBRIUM_TORQUE": "扭矩图峰值 == torque_value",
    "EQUILIBRIUM_TORQUE_POWER": "torque_value == 9550·P/n",
    "EQUILIBRIUM_DEFLECTION_BC": "支承点挠度边界条件",
}

UNITS = {
    "EQUILIBRIUM_FORCE_XY": "N",
    "EQUILIBRIUM_FORCE_XZ": "N",
    "EQUILIBRIUM_AXIAL": "N",
    "EQUILIBRIUM_MOMENT_XY": "N·mm",
    "EQUILIBRIUM_MOMENT_XZ": "N·mm",
    "EQUILIBRIUM_TORQUE": "N·m",
    "EQUILIBRIUM_TORQUE_POWER": "N·m",
    "EQUILIBRIUM_DEFLECTION_BC": "μm",
}


def _val(obj, key, default=0.0):
    if isinstance(obj, dict):
        v = obj.get(key, default)
    else:
        v = getattr(obj, key, default)
    try:
        return float(v or 0.0)
    except (TypeError, ValueError):
        return float(default)


def _kind(load):
    lt = load.get("load_type") if isinstance(load, dict) else getattr(load, "load_type", None)
    return getattr(lt, "value", lt)


def _pos(load):
    p = load.get("position") if isinstance(load, dict) else getattr(load, "position", None)
    return None if p is None else float(p)


def _arm(x, xa, xb):
    """对 A 支点的力臂（严格静力：带符号，x − xa）。

    跨内载荷 x ∈ [xa, xb] → 力臂 = x − xa（与旧口径一致）；
    外伸载荷 x < xa → 力臂为负，x > xb → 力臂 > L。
    与 calculators/bending_calculator.py::calc_point_load_reactions 的
    R_B·L = F·(x_f − x_A) 同源（2026-12-27 统一为严格静力）。
    """
    if x is None:
        return 0.0
    return x - xa


def _interp(xs, ys, x0):
    if not xs or not ys or x0 is None:
        return 0.0
    if x0 <= xs[0]:
        return float(ys[0])
    if x0 >= xs[-1]:
        return float(ys[-1])
    for i in range(1, len(xs)):
        if xs[i] >= x0:
            x1, x2 = xs[i - 1], xs[i]
            y1, y2 = ys[i - 1], ys[i]
            if x2 == x1:
                return float(y2)
            t = (x0 - x1) / (x2 - x1)
            return float(y1 + (y2 - y1) * t)
    return float(ys[-1])


def check_equilibrium(params, diagrams=None):
    """返回 (checks, summary)。

    checks: [{code, label, residual, scale, tol, ok, unit, message}]
    summary: {code: {"residual":…, "scale":…, "tol":…, "ok":…}}
    数据不完整（缺关键键）时跳过对应检查，不抛异常。
    """
    checks = []

    def add(code, residual, scale, detail="", blocking=True):
        tol = TOLERANCES[code]
        ok = abs(residual) <= tol * max(scale, 1e-12)
        r = round(residual, 6)
        msg = f"{LABELS[code]}残差 {r:g} {UNITS[code]}（容差 {tol:g}×规模 {scale:.6g}）"
        if detail:
            msg += "：" + detail
        checks.append({"code": code, "label": LABELS[code], "residual": residual,
                       "scale": scale, "tol": tol, "ok": ok, "blocking": blocking,
                       "unit": UNITS[code], "message": msg})

    try:
        x_de = float(params["o_DE_bearing_force"])
        x_nde = float(params["o_NDE_bearing_force"])
    except (KeyError, TypeError, ValueError):
        return checks, {}
    xa, xb = min(x_de, x_nde), max(x_de, x_nde)
    L = xb - xa
    if L <= 0:
        return checks, {}

    gears = list(params.get("gears") or [])
    ext = list(params.get("ext_loads") or [])
    ext_radial = sum(_val(l, "magnitude") for l in ext if _kind(l) == "radial")
    ext_axial = sum(_val(l, "magnitude") for l in ext if _kind(l) == "axial")
    ext_moment = sum(_val(l, "magnitude") for l in ext if _kind(l) == "moment") * 1000.0

    # 结果侧（总支反力，含齿轮带/键带等全部来源）
    try:
        fr_xy_de = float(params["Fr_xy_DE_total"])
        fr_xy_nde = float(params["Fr_xy_NDE_total"])
        fr_xz_de = float(params["Fr_xz_DE_total"])
        fr_xz_nde = float(params["Fr_xz_NDE_total"])
    except (KeyError, TypeError, ValueError):
        return checks, {}

    gear_radial_terms = [(_val(g, "force_radial"), _pos(g)) for g in gears]
    gear_tan_terms = [(_val(g, "force_tangential"), _pos(g)) for g in gears]

    # ---- 1. xy 平面力平衡 ----
    terms_xy = [fr_xy_de, fr_xy_nde] + [f for f, _ in gear_radial_terms] + [ext_radial]
    scale = sum(abs(t) for t in terms_xy)
    add("EQUILIBRIUM_FORCE_XY", math.fsum(terms_xy), scale)

    # ---- 2. xz 平面力平衡 ----
    terms_xz = [fr_xz_de, fr_xz_nde] + [f for f, _ in gear_tan_terms]
    add("EQUILIBRIUM_FORCE_XZ", math.fsum(terms_xz), sum(abs(t) for t in terms_xz))

    # ---- 3. 轴向力平衡 ----
    # 两种固定方式口径（与 calculators/axial_force_calculator.py 的 Fa 定义一致）：
    #   单侧固定+单侧固定： Fa_DE + Fa_NDE + ΣFa = 0（两轴承分担，符号相反）
    #   双侧固定/浮动：     Fa_固定端 = ΣFa → Fa_DE + Fa_NDE − ΣFa = 0
    de_style = params.get("DE_bearing_mountingstyle")
    nde_style = params.get("NDE_bearing_mountingstyle")
    try:
        fa_de = float(params["Fa_DE_bearing"])
        fa_nde = float(params["Fa_NDE_bearing"])
    except (KeyError, TypeError, ValueError):
        fa_de = fa_nde = None
    if fa_de is not None:
        sum_loads = math.fsum([_val(g, "force_axial") for g in gears] + [ext_axial])
        if (de_style, nde_style) == ("单侧固定", "单侧固定"):
            resid = fa_de + fa_nde + sum_loads
        elif (de_style, nde_style) in (("双侧固定", "浮动"), ("浮动", "双侧固定")):
            resid = fa_de + fa_nde - sum_loads
        else:
            resid = None            # 未建模的固定组合：由 BEARING_FIXING_COMBO_UNSUPPORTED 报
        if resid is not None:
            add("EQUILIBRIUM_AXIAL", resid, abs(fa_de) + abs(fa_nde) + abs(sum_loads))

    # ---- 4/5. 对 A 支点取矩 ----
    # B 侧支反力（报告值 = -R_B）
    fr_xy_b = fr_xy_nde if x_nde == xb else fr_xy_de
    fr_xz_b = fr_xz_nde if x_nde == xb else fr_xz_de
    r_b_xy = -fr_xy_b
    r_b_xz = -fr_xz_b

    # xy：弯矩 = R_B·L − Σ F_radial·arm − Σ(齿轮轴向力弯矩 + 外部弯矩)
    m_gear = 0.0
    for g in gears:
        dm = _val(g, "dm")
        m_gear += _val(g, "force_axial") * (dm / 2.0)
    couples_xy = m_gear + ext_moment
    arm_sum_xy = 0.0
    for f, x in gear_radial_terms:
        arm_sum_xy += f * _arm(x, xa, xb)
    for l in ext:
        if _kind(l) == "radial":
            arm_sum_xy += _val(l, "magnitude") * _arm(_pos(l), xa, xb)
    resid_xy = r_b_xy * L - arm_sum_xy - couples_xy
    scale_xy = abs(r_b_xy * L) + abs(arm_sum_xy) + abs(couples_xy)
    add("EQUILIBRIUM_MOMENT_XY", resid_xy, scale_xy)

    # xz：R_B·L − Σ F_tan·arm
    arm_sum_xz = 0.0
    for f, x in gear_tan_terms:
        arm_sum_xz += f * _arm(x, xa, xb)
    resid_xz = r_b_xz * L - arm_sum_xz
    add("EQUILIBRIUM_MOMENT_XZ", resid_xz, abs(r_b_xz * L) + abs(arm_sum_xz))


    # ---- 6. 扭矩 ----
    # 未声明键（扭矩图按"无键传递"=0，NO_KEY_DECLARED）时扭矩检查无意义 → 跳过。
    tq_val = params.get("torque_value")
    if tq_val is not None and float(tq_val) == 0.0:
        tq_val = None
    if tq_val is not None:
        tq_val = float(tq_val)
        # 扭矩图峰值（优先用 diagrams 的扭矩曲线，其次 torque_samples）
        t_peak = None
        if diagrams:
            tq = (diagrams.get("torque") or {})
            ys = tq.get("y") or (tq.get("samples") or {}).get("y")
            if ys:
                t_peak = max(abs(float(v)) for v in ys if v is not None)
        if t_peak is None:
            ts = params.get("torque_samples") or {}
            ys = ts.get("y") if isinstance(ts, dict) else None
            if ys:
                t_peak = max(abs(float(v)) for v in ys if isinstance(v, (int, float)))
        if t_peak is not None:
            add("EQUILIBRIUM_TORQUE", t_peak - abs(tq_val), max(t_peak, abs(tq_val)))
        try:
            p_kw = float(params["Load_power"])
            n_rpm = float(params["Load_rev"])
        except (KeyError, TypeError, ValueError):
            p_kw = n_rpm = None
        if p_kw and n_rpm:
            t_expected = 9550.0 * p_kw / n_rpm
            add("EQUILIBRIUM_TORQUE_POWER", tq_val - t_expected,
                max(abs(tq_val), abs(t_expected)),
                detail="按工程常数 9550·P/n 换算")

    # ---- 7. 挠度边界条件 ----
    if diagrams:
        df = diagrams.get("deflection") or {}
        xs = df.get("x") or []
        ys = df.get("total_um") or []
        if xs and ys:
            d_de = _interp(xs, ys, x_de)
            d_nde = _interp(xs, ys, x_nde)
            scale = max(max(abs(float(v)) for v in ys), 1e-12)
            resid = max(abs(d_de), abs(d_nde))
            add("EQUILIBRIUM_DEFLECTION_BC", resid, scale,
                detail=f"DE={d_de:.4g} μm, NDE={d_nde:.4g} μm")

    summary = {c["code"]: {"residual": c["residual"], "scale": c["scale"],
                           "tol": c["tol"], "ok": c["ok"]} for c in checks}
    return checks, summary
