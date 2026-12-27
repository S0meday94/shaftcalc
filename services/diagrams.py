# services/diagrams.py
"""
图表数据服务（W3）：把"画图要用的曲线"收编成一个模块，桌面版与 Web 共用。

三个来源，全部是**原有算法**（不新造模型）：
  弯矩  calculators.bending_moments.compute_bending_curves   (10000 点, 单位 N·m)
        单位口径已实测：曲线峰值 438.015 vs 已金标验证的标量峰值 438.216（N·m 同单位）
  挠度  calculators.deflection_calculator（直接积分法）
  扭矩  results.torque_samples（W1 已有，101 点，已金标验证）

说明：从密集曲线取关键位置弯矩、×1000 转 N·mm 的逻辑在
  `bending_moments_for_deflection` 里，只用纯算法（不依赖 Qt / matplotlib）。

降采样（保峰）：
  compute_bending_curves 返回 10000 点 × 5 条曲线，直接进 HTTP 会是几 MB。
  这里降到 ~600 点，并**强制保留全部特征位置**（轴承/齿轮/外载/轴段交界），
  避免均匀抽样漏掉峰值。注意曲线在轴承压力中心处有真实跳变，所以插值取
  值时必须落在节点上，不能用 np.interp 在跳变区间内取值。
"""

import numpy as np

from calculators.bending_moments import compute_bending_curves
from calculators.deflection_calculator import DeflectionCalculator

BENDING_POINTS = 601          # 弯矩曲线传输点数（含锚点）
TORQUE_POINTS = 401           # 扭矩曲线传输点数（含全部跳变点）
TORQUE_EPS = 1e-7             # 求左右极限用的微扰（mm，仅用于外推取点）
DEFLECTION_POINTS = 201       # 挠度曲线传输点数
BENDING_UNIT = "N·m"
DEFLECTION_UNIT = "μm"
TORQUE_UNIT = "N·m"

_BENDING_SERIES = ("y_Mxy_Fr_dense", "y_Mxz_Fr_dense", "y_M_Fr_dense",
                   "y_Mxy_ext_radial_dense", "y_Mxy_B_ext_dense")


def _downsample(x, series, n, anchors=()):
    """均匀取 n 点 + 强制并入锚点，再在原始网格上插值。"""
    xs = np.asarray(x, dtype=float)
    lo, hi = float(xs[0]), float(xs[-1])
    targets = set(np.linspace(lo, hi, n).tolist())
    for a in _floats(anchors):
        if lo <= a <= hi:
            targets.add(a)
    t = np.array(sorted(targets))
    out = {"x": [float(v) for v in t]}
    for key, values in series.items():
        out[key] = [float(v) for v in np.interp(t, xs, np.asarray(values, dtype=float))]
    return out


_JUMP_REL_TOL = 1e-9    # 左/右极限相对差超过它才算"真跳变"
# 跳变宽度：calculators/bending_moments.py 的 fr_table 用 `(x, x ± 1e-4)` 一对点
# 表达零宽跳变。宽度 1e-4 mm 比密集网格 0.04 mm 小 400 倍、比传输网格 0.67 mm 小
# 6700 倍 —— 于是 **"模型节点落在 p 还是 p±1e-4"从曲线上根本无法判断**（两种解都
# 自洽，相差 slope×1e-4；实测齿轮处 7e-4）。所以跳变的值**不从曲线推**，而是显式
# 取模型标量（见 _MOMENT_JUMPS）——那些标量正是轴图与疲劳校核用的数。

# 零宽跳变的**声明表（固定位置部分）**：位置键 → {曲线系列: (左值键, 右值键)}，None 表示该侧为 0。
# 与 fr_table 的构造一一对应（括号内是 calculators/bending_moments.py 的构造）：
#   DE 轴承中心  (o_DE_mid − 1e-4, 0)        → (o_DE_mid, *_DE_bearing_mid)   [case 1]
#   NDE 轴承中心 (o_NDE_mid, *_NDE_bearing_mid) → (o_NDE_mid + 1e-4, 0)       [case 1]
#   外部弯矩点   真·阶跃（无 1e-4 过渡）      : 0 → Ext_bending
# **齿轮部分是动态的**（每只齿轮一组），见 _moment_jumps()。
_MOMENT_JUMPS_BASE = {
    "o_DE_bearing_mid": {
        "y_Mxy_Fr_dense": (None, "Mxy_DE_bearing_mid"),
        "y_Mxz_Fr_dense": (None, "Mxz_DE_bearing_mid"),
        "y_M_Fr_dense": (None, "FrM_DE_bearing_mid"),
    },
    "o_NDE_bearing_mid": {
        "y_Mxy_Fr_dense": ("Mxy_NDE_bearing_mid", None),
        "y_Mxz_Fr_dense": ("Mxz_NDE_bearing_mid", None),
        "y_M_Fr_dense": ("FrM_NDE_bearing_mid", None),
    },
    "o_Ext_bending": {
        "y_Mxy_B_ext_dense": (None, "Ext_bending"),
    },
}

# 会跳变的锚点来源键（其余锚点只可能是拐点/连续点；齿轮按数量动态追加）
_ANCHOR_POS_KEYS = ("o_DE_bearing_force", "o_NDE_bearing_force", "o_DE_bearing_mid",
                    "o_NDE_bearing_mid", "o_gear_force", "o_Ext_force_radial",
                    "o_Ext_bending")


def _gear_positions(params):
    """[(索引 i（1 基）, 合力点位置), ...] —— 多齿轮时供锚点与跳变声明使用。

    单齿轮返回 [(1, o_gear_force)]（沿用旧键名 `o_gear_force` / `*_gear_force1/2`），
    第 i≥2 个齿轮用 `gear{i}_force` / `*_gear{i}_force1/2`。
    """
    out = []
    loads = params.get("gear_per_load") or []
    if len(loads) > 1:
        for idx, g in enumerate(loads, start=1):
            try:
                out.append((idx, float(g.get("position"))))
            except (TypeError, ValueError):
                continue
        if out:
            return out
    v = params.get("o_gear_force")
    try:
        return [(1, float(v))]
    except (TypeError, ValueError):
        return []


def _moment_jumps(params):
    """零宽跳变的完整声明表（齿轮部分按实际齿轮数量生成）。"""
    table = {k: dict(v) for k, v in _MOMENT_JUMPS_BASE.items()}
    for idx, _pos in _gear_positions(params):
        pkey = "o_gear_force" if idx == 1 else f"gear{idx}_force"
        sfx = "gear_force" if idx == 1 else f"gear{idx}_force"
        table[pkey] = {
            "y_Mxy_Fr_dense": (f"Mxy_{sfx}1", f"Mxy_{sfx}2"),
            "y_Mxz_Fr_dense": (f"Mxz_{sfx}1", f"Mxz_{sfx}2"),
            "y_M_Fr_dense": (f"FrM_{sfx}1", f"FrM_{sfx}2"),
        }
    return table


def _floats(values):
    out = []
    for v in values or ():
        try:
            out.append(float(v))
        except (TypeError, ValueError):
            continue
    return out


def _anchor_points(params):
    """锚点表 [(位置, [来源键, ...])]，按位置升序、已去重。

    锚点 = 特征位置（轴承压力中心/中心、齿轮合力点、外载位置、齿轮带边界、
    扭矩分段边界、轴两端）。同一位置可能来自多个键（0.0 既是轴端也可能是外载
    位置、216 既是齿轮带起点也是扭矩分段起点），所以位置 → 键列表。
    """
    by_pos = {}

    def add(key, v):
        if isinstance(v, bool):
            return
        try:
            fv = float(v)
        except (TypeError, ValueError):
            return
        if fv != fv or fv in (float("inf"), float("-inf")):
            return
        by_pos.setdefault(fv, [])
        if key is not None and key not in by_pos[fv]:
            by_pos[fv].append(key)

    add(None, 0.0)
    add(None, params.get("total_length"))
    for key in _ANCHOR_POS_KEYS:
        add(key, params.get(key))
    # 多齿轮：第 i≥2 个齿轮的合力点也要成为锚点（否则降采样把它处=拐点抹平）
    for idx, pos in _gear_positions(params):
        if idx >= 2:
            add(f"gear{idx}_force", pos)
    gear = params.get("gear_info") or {}
    add(None, gear.get("start"))
    add(None, gear.get("end"))
    # 多元件（P4c）才有的键：**逐只齿轮**的带端点也当锚点，免得降采样把第 2 个
    # 齿轮处的拐点抹平。单齿轮时该键不存在 → 零影响。
    #
    # ⚠️ 这里**只加齿轮带，绝不加 torque_elements**：扭矩传递元件的清单随"声明了
    # 哪些连接"变化，而锚点决定降采样位置 → 一旦加进来，"加一把键"就会改变弯矩曲线
    # 的采样点，直接违反门 A（连接元件不许碰力学）。实测：门 19 抓到过这一条。
    # 扭矩曲线的保真另有其道（build_torque 用 _torque_knots 取自分段，不靠这里）。
    for g in params.get("gears_info") or []:
        if isinstance(g, dict):
            add(None, g.get("start"))
            add(None, g.get("end"))
    for seg in params.get("segments") or []:
        if isinstance(seg, dict):
            add(None, seg.get("start"))
            add(None, seg.get("end"))
    return sorted(by_pos.items())


def _declared_jump(params, pos_keys, series):
    """该位置的声明跳变值 (左, 右)；未登记返回 None。"""
    table = _moment_jumps(params)
    for pk in pos_keys:
        spec = table.get(pk, {}).get(series)
        if spec is None:
            continue
        vals = []
        for key in spec:
            if key is None:
                vals.append(0.0)
                continue
            v = params.get(key)
            try:
                vals.append(float(v))
            except (TypeError, ValueError):
                vals = None
                break
        if vals is not None:
            return tuple(vals)
    return None


def _limits_at(xs, ys, p):
    """曲线在 p 处的左/右极限（源曲线分段线性，用相邻单元的斜率外推到 p）。

    这是给**拐点**（如轴承压力中心处弯矩的 V 形极小值）用的：密集网格 0.04 mm
    跨过拐点，`np.interp` 取到的是两侧的连线值（实测 175.905 处得 0.098 N·m，
    真值 0），而外推能精确恢复节点值。零宽跳变不走这里（见 _MOMENT_JUMPS）。
    """
    n = len(xs)
    i = max(0, min(int(np.searchsorted(xs, p, side="right")) - 1, n - 2))
    if xs[i] == p:
        left = float(ys[i])
    elif i >= 1:
        sl = (ys[i] - ys[i - 1]) / (xs[i] - xs[i - 1])
        left = float(ys[i] + sl * (p - xs[i]))
    else:
        left = float(ys[i])
    if i + 2 <= n - 1:
        sr = (ys[i + 2] - ys[i + 1]) / (xs[i + 2] - xs[i + 1])
    else:
        sr = 0.0
    right = float(ys[i + 1] + sr * (p - xs[i + 1]))
    return left, right


def _is_jump(left, right):
    return abs(left - right) > _JUMP_REL_TOL * max(1.0, abs(left), abs(right))


def _apply_anchor_limits(data, curves, params, points):
    """把锚点位置的曲线取值改成**精确值**，跳变处输出同 x 双点（Web 传输专用）。

    三种被网格抹平的情形，一并修掉：
      1. **零宽跳变**（齿轮合力点、轴承中心、外部弯矩点）：值取 `_MOMENT_JUMPS`
         登记的模型标量，位置取锚点，输出 `(p, 左值)` + `(p, 右值)` 同 x 双点
         （与扭矩曲线同一画法：前端本来就按"可竖直跳变"渲染）；
      2. **拐点**（轴承压力中心处弯矩的 V 形极小值）：取左右极限（= 节点真值）；
      3. 同一位置被多个锚点重复登记 —— 只输出一次。

    这样曲线峰值与标量峰值、曲线在齿轮点的取值与 `*_gear_force1/2` 才逐位一致；
    否则网页画出来是被抹平的斜坡，与轴图、疲劳校核用的标量对不上。
    """
    xs = np.asarray(curves["x_dense"], dtype=float)
    lo, hi = float(xs[0]), float(xs[-1])
    keys = [k for k in _BENDING_SERIES if k in data]
    dense = {k: np.asarray(curves[k], dtype=float) for k in keys}
    remove, extra = set(), []
    for p, pos_keys in points:
        if not (lo <= p <= hi):
            continue
        lims = {k: _limits_at(xs, dense[k], p) for k in keys}
        remove.add(p)
        lvals, rvals = {}, {}
        for k in keys:
            pair = _declared_jump(params, pos_keys, k) or lims[k]
            lvals[k], rvals[k] = pair
        if any(_is_jump(lvals[k], rvals[k]) for k in keys):
            extra.append((p, lvals))
            extra.append((p, rvals))
        else:
            extra.append((p, lvals))          # 连续点/拐点：单点
    if not extra:
        return
    x0 = data["x"]
    series = {k: data[k] for k in keys}
    keep = [i for i, v in enumerate(x0) if v not in remove]
    out_x = [x0[i] for i in keep]
    out = {k: [series[k][i] for i in keep] for k in keys}
    # sorted 稳定排序：同 x 的"左值"必排在"右值"之前；插入用 side='right'
    # 才会落在同 x 已有元素之后（否则右值会插到左值前面去）。
    for xv, vals in sorted(extra, key=lambda t: t[0]):
        idx = int(np.searchsorted(np.asarray(out_x, dtype=float), xv, side="right"))
        out_x.insert(idx, xv)
        for k in keys:
            out[k].insert(idx, vals[k])
    data["x"] = out_x
    data.update(out)


def _torque_segments(params):
    """扭矩分段函数的分段列表（force_calculator.torque_diagram 产出）。"""
    return [s for s in (params.get("segments") or []) if isinstance(s, dict)]


def _torque_knots(params):
    """全部跳变点：各分段的起止位置（去掉 inf）。"""
    L = float(params.get("total_length") or 0.0)
    ks = {0.0, L}
    for s in _torque_segments(params):
        for key in ("start", "end"):
            v = s.get(key)
            if isinstance(v, (int, float)) and np.isfinite(v) and 0.0 <= v <= L:
                ks.add(float(v))
    return sorted(ks)


def _limit_at(torque_func, x, side, total_length):
    """跳变点处的**精确**左/右极限。

    直接在 x∓ε 取值会留下 |斜率|·ε 的残差（实测 3e-5 N·m）。而函数在每个
    分段内部是**线性**的，所以可以用同段内两点**线性外推**到 x，得到解析极限
    （残差降到浮点噪声，~1e-12）。
    """
    e = TORQUE_EPS
    if side < 0:
        x1, x2 = max(0.0, x - e), max(0.0, x - 2 * e)
    else:
        x1, x2 = min(total_length, x + e), min(total_length, x + 2 * e)
    if x1 == x2:
        return float(torque_func(x1))
    y1, y2 = float(torque_func(x1)), float(torque_func(x2))
    slope = (y1 - y2) / (x1 - x2)
    return y1 + slope * (x - x1)


def build_torque(params, points=TORQUE_POINTS):
    """扭矩曲线（N·m）。

    **不能用均匀采样**：原始 `torque_func` 是分段线性函数，且**含竖直跳变**
    （例：S1 在 x=164 处从 Tmax 直落到 0 —— 常量段结束即是 ramp 的另一支）。
    只按均匀网格取点会把跳变画成斜线，实测最大偏差可达 97.5%·Tmax。

    这里的做法：
      1. 采样点 = 均匀网格 ∪ **全部跳变点**；
      2. 每个跳变点补一对同 x 的点（左极限、右极限），让折线在该处竖直；
      3. 输出的折线**保真重建**原函数（斜坡内部误差 ~1e-12）。
    """
    torque_func = params.get("torque_func")
    if not callable(torque_func):
        return None
    total_length = float(params.get("total_length") or 0.0)
    if total_length <= 0:
        return None
    knots = _torque_knots(params)

    xs = set(np.linspace(0.0, total_length, points).tolist())
    xs.update(knots)
    xs = sorted(xs)

    ox, oy = [], []
    for x in xs:
        if x in set(knots):
            # 左右极限各一个点：同 x 两个点 → 折线竖直
            yl = _limit_at(torque_func, x, -1, total_length)
            yr = _limit_at(torque_func, x, +1, total_length)
            ox.append(x); oy.append(yl)
            ox.append(x); oy.append(yr)
        else:
            ox.append(x); oy.append(float(torque_func(x)))

    return {
        "x": ox, "y": oy, "unit": TORQUE_UNIT,
        "knots": knots,
        "markers": _torque_markers(params),
        "max": float(params.get("torque_value") or 0.0),
        "note": "含跳变点左右极限（同 x 双点），可竖直跳变",
    }


def _torque_markers(params):
    """扭矩图上的位置标注：键传递区间 + 齿轮区间（都取自原始分段信息）。

    多元件（P4c）走 `torque_elements` 逐元件标注（每只齿轮、每条键各一对起/止），
    单齿轮沿用旧标注（"齿轮左/右" + "平键N起/止"）—— 旧口径一个字都不动。
    """
    out = []
    gears_multi = params.get("gears_info") or []
    if len(gears_multi) > 1:
        for el in params.get("torque_elements") or []:
            if not isinstance(el, dict):
                continue
            name = el.get("name") or ("齿轮" if el.get("kind") == "gear" else "键")
            for tag, key in (("起", "start"), ("止", "end")):
                v = el.get(key)
                if isinstance(v, (int, float)):
                    out.append({"label": f"{name}{tag}", "x": float(v),
                                "source": "torque_elements"})
        return sorted(out, key=lambda m: (m["x"], m["label"]))
    gear = params.get("gear_info") or {}
    for label, key in (("齿轮左", "start"), ("齿轮右", "end")):
        v = gear.get(key)
        if isinstance(v, (int, float)):
            out.append({"label": label, "x": float(v), "source": f"gear_info.{key}"})
    for i, k in enumerate(params.get("valid_keys") or []):
        pos, ln = k.get("pos"), k.get("len")
        if not isinstance(pos, (int, float)) or not isinstance(ln, (int, float)):
            continue
        name = {"parallel": "平键", "splined": "花键"}.get(k.get("type"), k.get("type") or "键")
        out.append({"label": f"{name}{i + 1}起", "x": float(pos - ln / 2.0), "source": "valid_keys"})
        out.append({"label": f"{name}{i + 1}止", "x": float(pos + ln / 2.0), "source": "valid_keys"})
    return sorted(out, key=lambda m: m["x"])


def bending_moments_for_deflection(params, segments=None):
    """取关键位置弯矩（供挠度计算）。

    取密集曲线用纯算法 compute_bending_curves（不依赖 Qt / matplotlib）。
    返回 set_bending_moments() 需要的 {FrMxy/FR_extMxy/B_extMxy/FrMxz: {位置: N·mm}}。
    """
    curves = compute_bending_curves(params)
    x_dense = curves["x_dense"]
    segments = params["shaft_segments"] if segments is None else segments
    total_length = sum(seg["length"] for seg in segments)

    probe = DeflectionCalculator()
    probe.set_shaft_segments(segments)
    probe.set_bearing_params({
        "o_DE_bearing_force": params.get("o_DE_bearing_force", 0.0),
        "o_NDE_bearing_force": params.get("o_NDE_bearing_force", total_length),
    })
    probe.set_load_params({
        "o_Fr": params.get("o_gear_force", 0.0),
        "Fr": params.get("gear_force_radial", 0.0),
    })

    moments = {"FrMxy": {}, "FR_extMxy": {}, "B_extMxy": {}, "FrMxz": {}}
    for pos in probe.identify_segments():
        # N·m -> N·mm（与原实现一致，原代码注释即如此）
        moments["FrMxy"][pos] = float(np.interp(pos, x_dense, curves["y_Mxy_Fr_dense"])) * 1000.0
        moments["FR_extMxy"][pos] = float(np.interp(pos, x_dense, curves["y_Mxy_ext_radial_dense"])) * 1000.0
        moments["B_extMxy"][pos] = float(np.interp(pos, x_dense, curves["y_Mxy_B_ext_dense"])) * 1000.0
        moments["FrMxz"][pos] = float(np.interp(pos, x_dense, curves["y_Mxz_Fr_dense"])) * 1000.0
    return moments


def build_bending(params, points=BENDING_POINTS):
    """弯矩图数据（N·m）+ 特征位置标记。

    降采样后锚点一律走**精确值**（见 _apply_anchor_limits）：零宽跳变处给同 x
    双点（值取模型标量）、拐点处给节点真值 —— 否则曲线在齿轮合力点/轴承中心/
    压力中心处被抹成斜坡或削平，与标量、轴图、疲劳校核用的数对不上。
    """
    curves = compute_bending_curves(params)
    anchors = _anchor_points(params)
    data = _downsample(curves["x_dense"],
                       {k: curves[k] for k in _BENDING_SERIES},
                       points, [p for p, _ in anchors])
    _apply_anchor_limits(data, curves, params, anchors)
    data["unit"] = BENDING_UNIT
    data["markers"] = _markers(params)
    return data


def _markers(params):
    """图上要标注的位置（全部取自已金标验证的 results 标量）。"""
    picks = (
        ("DE轴承中心", "o_DE_bearing_mid"), ("DE轴承压力中心", "o_DE_bearing_force"),
        ("NDE轴承中心", "o_NDE_bearing_mid"), ("NDE轴承压力中心", "o_NDE_bearing_force"),
        ("齿轮合力点", "o_gear_force"), ("外部径向力", "o_Ext_force_radial"),
        ("外部弯矩", "o_Ext_bending"),
    )
    out = []
    for label, key in picks:
        v = params.get(key)
        if v is None:
            continue
        try:
            out.append({"label": label, "x": float(v), "source": key})
        except (TypeError, ValueError):
            continue
    return out


def build_deflection(params, chain, points=DEFLECTION_POINTS):
    """挠度曲线（μm）。接线顺序完全复刻桌面版 update_deflection_tab()。"""
    segments = params["shaft_segments"]
    total_length = float(params.get("total_length") or sum(s["length"] for s in segments))
    dc = chain.deflection_calculator
    dc.set_shaft_segments(segments)
    dc.set_bearing_params({
        "o_DE_bearing_force": params.get("o_DE_bearing_force", 0.0),
        "o_DE_bearing_mid": params.get("o_DE_bearing_mid", 0.0),
        "o_NDE_bearing_force": params.get("o_NDE_bearing_force", total_length),
        "o_NDE_bearing_mid": params.get("o_NDE_bearing_mid", total_length),
    })
    dc.set_load_params({
        "o_Fr": params.get("o_gear_force", 0.0),
        "Fr": params.get("gear_force_radial", 0.0),
        "Fr_direction": params.get("Fr_direction", "down"),
        "Ft_direction": params.get("Ft_direction", "forward"),
        "Fa_direction": params.get("Fa_direction", "left"),
        "Ext_force_radial_direction": params.get("Ext_force_radial_direction", "down"),
        "Ext_bending_direction": params.get("Ext_bending_direction", "clockwise"),
    })
    dc.set_bending_moments(bending_moments_for_deflection(params, segments))

    dense = dc.calculate_dense_deflection(num_points=points)
    if not dense:
        return {"x": [], "xy_um": [], "xz_um": [], "total_um": [], "unit": DEFLECTION_UNIT,
                "markers": _markers(params), "empty": True}
    xs = sorted(dense)
    return {
        "x": [float(q) for q in xs],
        "xy_um": [float(dense[q]["deflection_xy_um"]) for q in xs],
        "xz_um": [float(dense[q]["deflection_xz_um"]) for q in xs],
        "total_um": [float(dense[q]["total_deflection_um"]) for q in xs],
        "unit": DEFLECTION_UNIT,
        "markers": _markers(params),
    }


def build_stress_summary(params, chain, top=12):
    """危险截面摘要：取 |σ_mv| 最大的若干位置（全量 10003 点不适合进 HTTP）。"""
    results = chain.stress_calculator.get_stress_results()
    if not results:
        return {"unit": "MPa", "top": [], "max": None}
    rows = [r for r in results if isinstance(r, dict) and r.get("sigma_mv") is not None]
    if not rows:
        return {"unit": "MPa", "top": [], "max": None}
    ranked = sorted(rows, key=lambda r: abs(float(r["sigma_mv"])), reverse=True)[:top]
    keep = ("position", "diameter", "sigma_zdmax", "sigma_bmax", "tau_tmax",
            "sigma_mv", "tau_mv", "bending_moment_total", "torque", "axial_force")
    return {
        "unit": "MPa",
        "max": {k: _num(ranked[0].get(k)) for k in keep},
        "top": [{k: _num(r.get(k)) for k in keep} for r in ranked],
        "point_count": len(results),
    }


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def build_diagrams(params, chain, bending_points=BENDING_POINTS,
                   deflection_points=DEFLECTION_POINTS):
    """一次算齐所有图表数据。单条曲线失败不影响其它曲线（warnings 里说明）。"""
    out, warnings = {}, []
    builders = (("bending", lambda: build_bending(params, bending_points)),
                ("torque", lambda: build_torque(params)),
                ("deflection", lambda: build_deflection(params, chain, deflection_points)),
                ("stress", lambda: build_stress_summary(params, chain)))
    for name, fn in builders:
        try:
            out[name] = fn()
        except Exception as e:  # noqa: BLE001
            warnings.append(f"{name} 图表数据计算失败: {type(e).__name__}: {e}")
            out[name] = None
    return out, warnings
