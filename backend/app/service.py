# backend/app/service.py
"""
服务层（W1）：API 请求 ↔ 计算流水线之间的翻译与编排

职责（《Web化改造设计文档》§3.2「收编散落在界面层的逻辑」）：
  1. 结构化请求 → 计算模块消费的**扁平 params 字典**（键名沿用旧代码，单位统一）；
  2. 每个请求**新建一套计算器实例链**（CalculatorChain），绝不共享 —— 计算器有状态；
  3. 收集计算层的告警（notify_error）作为 warnings 返回，不静默；
  4. 结果按公开 JSON 口径序列化。

注意：本模块只用后端 venv（无 PyQt5 / matplotlib）。
"""

import time
from typing import Any, Dict, List, Optional, Tuple

from calculators.load_spectrum_calculator import SpectrumError
from calculators.bearing_calculator import (bearing_fulcrum_offset,
                                            bearing_pressure_center_a)
from calculators.force_calculator import (ROLE_IN, collect_transfer_bands,
                                          merge_transfer_bands)
from models.load_model import (ConnectionType, Direction, GearLoad, LoadType,
                              PointLoad, default_ext_load_name, get_connections)
from services.diagrams import build_diagrams
from services.diagnostics import CalculationDiagnostics
from services.equilibrium import check_equilibrium
from services.params import validate_params
from services.pipeline import CalculatorChain, run_core
from services.safety import run_safety_factors
from services.serialize import plain, serialize_loads, serialize_results
from services.spectrum import run_spectrum
from app import provenance as _prov
from utils import notify


class CalcError(Exception):
    """带字段定位的业务校验错误（API 会转成结构化错误体）。"""

    def __init__(self, message: str, field: str = "request",
                 errors: Optional[List[Dict[str, Any]]] = None):
        super().__init__(message)
        self.field = field
        self.message = message
        # 可一次带多条（几何校验会收集全部越界项），handler 原样输出
        self.errors = errors or [{"field": field, "code": "business_rule", "message": message}]


# --------------------------------------------------------------------------
# 请求 → 扁平 params
# --------------------------------------------------------------------------
def build_params(req) -> Dict[str, Any]:
    """把结构化请求翻译成计算模块使用的扁平参数字典。"""
    params: Dict[str, Any] = {}

    # 旧工程文件（扁平字典）先铺底，结构化字段随后覆盖
    if req.legacy_params:
        params.update(req.legacy_params)

    shaft = req.shaft
    params["material"] = shaft.material
    if getattr(shaft, "custom_material", None) is not None:
        params["custom_material"] = shaft.custom_material.model_dump()
    params["Load_power"] = shaft.power_kW
    params["Load_rev"] = shaft.speed_rpm
    params["Load_direction"] = shaft.direction
    params["shaft_segments"] = [
        {"length": s.length, "diameter": s.diameter, "inner": s.inner,
         "deff": s.deff, "Rz": s.Rz}
        for s in shaft.segments
    ]

    for side, b in (("DE", req.bearings.DE), ("NDE", req.bearings.NDE)):
        params[f"{side}_bearing_pos"] = b.position
        params[f"{side}_bearing_group"] = b.group
        params[f"{side}_bearing_mounting"] = b.mounting
        params[f"{side}_bearing_mountingstyle"] = b.mounting_style
        params[f"{side}_bearing_T"] = b.T
        params[f"{side}_bearing_a"] = b.a
        params[f"{side}_bearing_e"] = b.e
        params[f"{side}_bearing_Y"] = b.Y
        params[f"{side}_bearing_a_ball"] = b.a_ball
        params[f"{side}_bearing_R"] = b.R

    # ---- 齿轮：首个齿轮的字段落到兼容键（旧代码按单齿轮读取）；全列表进 gears
    g0 = req.gears[0]
    params["gear_z"] = g0.z
    params["gear_mn"] = g0.mn
    params["gear_b"] = g0.b
    params["gear_alpha_n"] = g0.alpha_n
    params["gear_beta_n"] = g0.beta_n
    params["gear_direction"] = g0.hand
    params["gear_pos"] = g0.position
    params["gears"] = [
        GearLoad(
            load_type=LoadType.GEAR,
            position=g.position,
            z=g.z, mn=g.mn, beta_n=g.beta_n, b=g.b, name=g.name,
            power=g.power_kW if g.power_kW is not None else shaft.power_kW,
            role=getattr(g, "role", "自动"),
        )
        for g in req.gears
    ]

    # ---- 外部载荷：各类型首个落到兼容键；全列表进 ext_loads
    def first(kind):
        return next((l for l in req.ext_loads if l.type == kind), None)

    radial, axial, moment = first("radial"), first("axial"), first("moment")
    params["Ext_force_radial"] = radial.magnitude if radial else 0.0
    params["Ext_force_radial_pos"] = radial.position if radial and radial.position is not None else 0.0
    params["Ext_force_axial"] = axial.magnitude if axial else 0.0
    params["Ext_bending"] = moment.magnitude if moment else 0.0
    params["Ext_bending_pos"] = moment.position if moment and moment.position is not None else 0.0

    kind_map = {"radial": LoadType.RADIAL, "axial": LoadType.AXIAL, "moment": LoadType.MOMENT}
    params["ext_loads"] = [
        PointLoad(load_type=kind_map[l.type], position=l.position,
                  magnitude=l.magnitude,
                  name=l.name or default_ext_load_name(kind_map[l.type]))
        for l in req.ext_loads
    ]

    # ---- 缺口参数（键名与 widget get_data() 一致）
    for key, value in req.notch.model_dump().items():
        if key == "connections":
            # 由下面单独处理：未声明时**不落 None**，否则 API/金标的键集会被改（旧契约不变）
            continue
        params[key] = value

    # ---- 连接元件（P4b）：声明了 connections 就以它为准 ----
    # 同时把**第一条**平键/花键写回旧字段 —— 扭矩图（valid_keys）与几何护栏仍按旧单键
    # 语义工作（多键扭矩属建议②/P4c）。空列表 = 用户声明"没有连接" → 旧键字段清零。
    if req.notch.connections is not None:
        conns = [c.model_dump() for c in req.notch.connections]
        params["connections"] = conns
        par = [c for c in conns if c["type"] == "parallel_key"]
        spl = [c for c in conns if c["type"] == "splined"]
        params["key_type"] = "平键" if par else ("花键" if spl else params.get("key_type", "平键"))
        params["parallel_key_pos"] = float(par[0]["position"] or 0.0) if par else 0.0
        params["parallel_key_len"] = float(par[0]["length"] or 0.0) if par else 0.0
        params["splined_key_pos"] = float(spl[0]["position"] or 0.0) if spl else 0.0
        params["splined_key_len"] = float(spl[0]["length"] or 0.0) if spl else 0.0
        params["splined_key_d"] = float(spl[0]["dBK"] or 0.0) if spl else 0.0
        params["splined_key_z"] = int(spl[0]["z"] or 0) if spl else 0
        params["splined_key_b"] = float(spl[0]["b"] or 0.0) if spl else 0.0

    # ---- 应力类型与系数
    st = req.stress_types
    params["axial_stress_type"] = st.axial
    params["torsion_stress_type"] = st.torsion
    params["bending_stress_type"] = st.bending
    params["Kzd"] = st.Kzd
    params["Kt"] = st.Kt
    params["Kb"] = st.Kb

    return params


# --------------------------------------------------------------------------
# 多齿轮：覆盖情况（P4c 起力学/扭矩/轴图都走到全部齿轮，不再有"结果不完整"）
# --------------------------------------------------------------------------
# 旧版这里有一条 `multigear_warning()`（"多齿轮暂不支持：扭矩图 / 轴向力分段 /
# 疲劳校核截面 / 轴图仍只按第 1 个齿轮"）。P4a 补了轴向力分段与弯矩逐载荷叠加，
# P4c 补了多段扭矩与逐元件轴图数据，**该告警的前提已经不成立**，故删除 ——
# 留着它才是真正的"结果不完整"（提示与事实不符）。齿轮座是否需要校核截面由
# `connection_warning()` 按"有没有声明连接"如实说明；覆盖性本身由
# tests/test_multigear_warning.py（门 17）逐层断言，不靠文本告警。


# --------------------------------------------------------------------------
# 连接元件：扭矩路径 / 未声明的齿轮座 / 过盈配合
# --------------------------------------------------------------------------
def _gear_bands(params):
    """[(齿轮名, 中心, 齿宽)]（不看 o_gear_force：build_params 之后、run_core 之前
    `o_gear_force` 还没算出来，位置就取用户输入的齿轮中点）。"""
    out = []
    for i, g in enumerate(params.get("gears") or [], 1):
        pos = getattr(g, "position", None)
        if pos is None:
            continue
        out.append((getattr(g, "name", "") or f"齿轮{i}", float(pos),
                    float(getattr(g, "b", 0.0) or 0.0)))
    return out


def connection_notes(params) -> List[Dict[str, str]]:
    """连接元件相关的口径提示（结构化）：[{code, severity, stage, message}]。

    P4c 起多键扭矩已按建议② 实现，所以旧版"多键时扭矩图仍只按第一条生成键带"
    的告警下线（那是事实变了，不是放宽容忍度）；改为**点名没有声明连接的齿轮座**
    —— 那才是"这里没有校核截面"的真实原因。

    SC-005 起同时返回结构化诊断（severity=WARNING：这些是用户口径/输入选择导致的
    "未校核"，不把整份结果降级成 partial；但每条都明确说明哪个校核截面没参与计算）。
    """
    conns = get_connections(params)
    keys = [c for c in conns
            if c.conn_type in (ConnectionType.PARALLEL_KEY, ConnectionType.SPLINED_KEY)]
    interference = [c for c in conns if c.conn_type is ConnectionType.INTERFERENCE]
    gears = _gear_bands(params)

    def label(c):
        name = c.name or c.conn_type.value
        return f"{name}@{c.position:g}mm" if c.position is not None else name

    notes: List[Dict[str, str]] = []
    if not keys:
        notes.append({
            "code": "NO_KEY_DECLARED", "severity": "WARNING", "stage": "connections",
            "message": (
                "未声明任何键连接（平键/花键）：扭矩图按\"无键传递\"处理（扭矩 = 0），"
                "扭转应力与含扭转的疲劳校核因此不具意义。请为传递扭矩的元件声明连接。")})
    # 齿轮座没有声明连接 → 该处不出校核截面。
    # 只在"多齿轮"或"用户显式管理连接（给了 connections）"时提示：老的单齿轮请求
    # 从来没有这个概念，不该被灌一条每次都在的提示（用户口径：没声明就不校核）。
    if gears and (len(gears) > 1 or params.get("connections") is not None):
        missing = []
        for name, pos, width in gears:
            lo, hi = pos - width / 2.0, pos + width / 2.0
            covered = any(c.position is not None and lo - 1e-9 <= c.position <= hi + 1e-9
                          for c in keys)
            if not covered:
                missing.append(f"{name}@{pos:g}mm")
        if missing:
            notes.append({
                "code": "GEAR_SEAT_NO_CONNECTION", "severity": "WARNING", "stage": "connections",
                "message": (
                    "齿轮座未声明连接（" + "、".join(missing) + "）：这些位置**不产生**校核截面。"
                    "要校核齿轮座，请在连接元件区为它添加平键/花键（中心位置 = 齿轮中点、"
                    "长度 = 键长）；齿轮带与键带重合时按**一处**传递处理。")})
    if interference:
        notes.append({
            "code": "INTERFERENCE_NOT_CHECKED", "severity": "WARNING", "stage": "connections",
            "message": (
                "已声明过盈配合（" + "、".join(label(c) for c in interference)
                + "），本版不做其缺口/应力集中计算，该处**没有**校核截面。")})
    return notes


def connection_warning(params) -> str:
    """连接元件相关的口径提示（拼成一条 warning 文本；无提示返回空串）。"""
    notes = connection_notes(params)
    if not notes:
        return ""
    return "【结果不完整】" + " ".join(n["message"] for n in notes)


# --------------------------------------------------------------------------
# 扭矩分配口径（P4c）：多输出元件时的分配假设必须说出来
# --------------------------------------------------------------------------
def torque_split_warning(params) -> str:
    """多输出元件时说明扭矩路径与分配口径；**扭矩不闭环**时按"结果不完整"报出来。

    为什么必须有：
      · 输出元件多于一个时，扭矩分配决定扭矩图的平台值 → 扭转应力 → 疲劳安全系数。
        未给出各元件功率时按**等分**处理，不说明就是静默假设；
      · 传递元件不足以把额定扭矩带走（ΣT ≠ 0）时，那部分扭矩只能从轴的**端部**
        离开模型。这是建议② §4 明确要求的"扭矩平衡校核"，不闭合必须说出来，
        不能默默画一条不闭环的曲线。
    只有一个输出元件且闭环（含单键单齿轮）→ 返回空串。
    """
    els = params.get("torque_elements") or []
    split = params.get("torque_split") or {}
    if not els:
        return ""

    def label(e):
        try:
            pos = f"@{float(e.get('pos')):g}mm"
        except (TypeError, ValueError):
            pos = ""
        return f"{e.get('name') or e.get('kind') or '元件'}{pos}"

    src = float(split.get("source_torque") or 0.0)
    residual = float(split.get("residual") or 0.0)
    tol = 1e-9 * max(1.0, abs(src))
    unbalanced = abs(residual) > tol
    from_end = split.get("mode") == "from_end"
    sourced_at_end = bool(split.get("from_shaft_end")) or from_end
    declared_src = split.get("role_source") == "declared"
    sinks = [e for e in els if e.get("role") == "out"]
    merged_els = [e for e in els if e.get("merged")]

    if (not unbalanced and not sourced_at_end and not merged_els
            and not split.get("overlap") and not declared_src and len(sinks) < 2):
        return ""

    parts = []
    path = " → ".join(
        f"{label(e)}（{'输入' if e.get('role') == 'in' else '输出'}）" for e in els)
    if from_end and len(els) == 1:
        parts.append(
            "本次只有 1 个传递元件（" + label(els[0])
            + "）：按「扭矩沿轴传来、在该元件处卸出」处理 —— 它被当作**输出**，"
            "扭矩从轴的端部进入模型。若它其实是输入端"
            "（例如这是输入轴上的小齿轮），请再声明另一端的输出元件（键/联轴器）。")
    elif sourced_at_end and not any(e.get("role") == "in" for e in els):
        parts.append(
            "没有元件声明为「输入」：按「扭矩从轴的端部进入、在下列输出元件处卸出」处理："
            + path + "。若实际是某个元件把扭矩带进轴，请把它的角色设为「输入」。")
    if declared_src:
        parts.append("扭矩角色按**显式声明**（不再按位置推断）：" + path + "。")
    if merged_els:
        parts.append(
            "以下元件带**重合**，已按**一处**传递合并（不做两次卸载）："
            + "；".join(f"{e.get('name')} ← " + "、".join(e["merged"]) for e in merged_els) + "。")
    if split.get("overlap"):
        parts.append(
            "元件带**部分重叠**（既非包含也非分离）：扭矩按各带各自的贡献叠加计算，"
            "曲线仍闭环。这种输入多半是元件位置/长度自相矛盾（键比齿轮毂还突出、"
            "两个齿轮齿宽叠在一起），请核对几何。")
    if unbalanced:
        parts.append(
            f"扭矩不闭环：传递元件的输入 − 输出 = {residual:+.2f} N·m（额定扭矩 {src:.2f} N·m）。"
            f"本次 {len(els)} 个传递元件：{path} —— 这些元件不足以把扭矩全部带来/带走，"
            "余下部分只能从**轴的端部**离开模型。若轴端并没有连到外部元件（联轴器/齿轮），"
            "请补上另一端的键连接或把元件位置改对。")
    if len(sinks) >= 2:
        total = float(split.get("sink_total") or 0.0)
        if split.get("mode") == "equal":
            powers = [float(e.get("power") or 0.0) for e in sinks]
            rev = float(params.get("Load_rev") or 0.0)
            if all(p > 0.0 for p in powers) and rev > 0:
                # 用户**填了**功率但总和对不上轴扭矩 → 退回等分（P4d 前文案会说成"未给功率"）
                how = (f"各输出元件按**等分**承担扭矩（各元件功率换算的扭矩 "
                       f"ΣP·9550/n = {sum(powers) * 9550.0 / rev:.2f} N·m 与额定扭矩 "
                       f"{src:.2f} N·m 不符，无法按功率分配）"
                       f"，每个 {total / len(sinks):.2f} N·m")
            else:
                how = ("各输出元件按**等分**承担扭矩（有元件没有给出功率）"
                       f"，每个 {total / len(sinks):.2f} N·m")
        elif split.get("mode") == "by_power_norm":
            nf = split.get("power_norm_factor")
            how = ("各输出元件按各自功率**归一化**分配（T_j = T·P_j/ΣP"
                   + (f"，归一化系数 {float(nf):.4g}" if nf else "") + "）")
        else:
            how = "各输出元件按各自功率分配"
        parts.append(
            f"本次 {len(els)} 个传递元件：{path}；{how}。"
            "扭矩图直接决定扭转应力与含扭转的疲劳安全系数；若实际传递的扭矩不同，"
            "请为各元件填写功率（或把元件位置调到与实际布置一致）。")
    if not parts:
        return ""
    head = "【结果不完整】" if unbalanced else "【扭矩分配口径】"
    return head + " ".join(parts)


# --------------------------------------------------------------------------
# 多载荷/扭矩闭合的结构化说明（SC-011 / P1-06）
# --------------------------------------------------------------------------
def load_sign_convention() -> Dict[str, str]:
    """符号约定（随响应返回，避免消费者猜）。与 schemas.ExtLoadInput 的 docstring 同源。"""
    return {
        "radial": "径向力，单位 N；正值 = 与参考方向同向（支反力/弯矩随之同号），负值反向",
        "axial": "轴向力，单位 N；与齿轮轴向力同向为正（叠加进 ΣFa），负值反向；不需要 position",
        "moment": "集中弯矩，单位 N·m（内部 ×1000 → N·mm）；正负号表示转向",
        "torque": "扭矩，单位 N·m；由传递元件（齿轮/键/花键）按输入→输出分配，正负号表示转向",
        "fixing": "轴承轴向力：DE 为 + 方向、NDE 为 − 方向；单侧固定+单侧固定时 Fa_DE+Fa_NDE+ΣFa=0",
    }


def torque_model_summary(params) -> Dict[str, Any]:
    """扭矩模型的结构化描述（角色 / 分配规则 / 是否闭环 / 残差）。

    改动前这些信息只以一句 warning 文本存在（TORQUE_SPLIT_ASSUMPTION），
    消费者无法区分「等分 / 按功率 / 从轴端进入」三种口径，也拿不到残差数值。
    """
    els = params.get("torque_elements") or []
    split = dict(params.get("torque_split") or {})
    # 经典形状（单齿轮 + 单键）：force_calculator 不产出 torque_elements
    # （那是"多元件"才追加的键，为了桌面/金标逐位不变）→ 这里按经典口径合成一份说明，
    # 角色字段如实标 "unspecified"：经典模型不区分输入/输出，只按扭矩图起点处传入。
    classic = not els
    if classic:
        gi = params.get("gear_info") or {}
        els = [{"name": "齿轮", "kind": "gear", "pos": gi.get("pos"),
                "role": "unspecified", "merged": None}]
        for i, k in enumerate(params.get("valid_keys") or [], start=1):
            els.append({"name": f"键{i}", "kind": k.get("type") or "key",
                        "pos": k.get("pos"), "role": "unspecified", "merged": None})
        if len(els) == 1 and not (params.get("valid_keys") or []):
            els = []
    src = float(split.get("source_torque") or 0.0)
    if not src:
        try:
            src = float(params.get("torque_value") or 0.0)
        except (TypeError, ValueError):
            src = 0.0
    residual = float(split.get("residual") or 0.0)
    tol = 1e-9 * max(1.0, abs(src))
    mode = split.get("mode") or ""
    sinks = [e for e in els if e.get("role") == "out"]
    sink_total = float(split.get("sink_total") or 0.0)
    share = None
    if len(sinks) >= 2 and mode == "equal":
        share = sink_total / len(sinks) if len(sinks) else None
    elements = []
    for e in els:
        try:
            pos = float(e.get("pos"))
        except (TypeError, ValueError):
            pos = None
        elements.append({
            "name": e.get("name") or e.get("kind") or "",
            "kind": e.get("kind") or "",
            "position": pos,
            "role": ("input" if e.get("role") == "in"
                     else "output" if e.get("role") == "out"
                     else "unspecified"),
            # 用户填的原值（自动/输入/输出），与算出的 role 并列便于核对（P4d）
            "declared_role": e.get("declared_role") or ("自动" if not classic else None),
            "merged": bool(e.get("merged")),
            "merged_from": list(e.get("merged") or []),
            # P4d：**每档 mode 都填**（改动前只在 equal 填，by_power 反而是 None）
            "torque_share_Nm": (e.get("torque") if (e.get("role") == "out"
                                                   and e.get("torque") is not None)
                                else (share if (e.get("role") == "out" and share is not None)
                                      else None)),
        })
    if classic:
        assumption = ("经典单齿轮+单键口径：扭矩在齿轮与键之间传递，"
                      "起点 = 扭矩图起点；经典模型不区分输入/输出角色"
                      "（要明确角色请把两端元件都声明出来）")
    else:
        _assume = {
            "equal": "各输出元件等分扭矩（元件未给各自功率）",
            "by_power": "各输出元件按各自功率分配",
            "by_power_norm": "各输出元件按各自功率归一化分配 T_j = T·P_j/ΣP（显式角色口径）",
            "from_end": "单传递元件：扭矩沿轴传来、在该元件处卸出（端部进入模型）",
            "single": "单个输出元件承担全部扭矩",
        }
        assumption = _assume.get(mode, "")
        if split.get("from_shaft_end") and mode != "from_end":
            assumption = (assumption + "；" if assumption else "") + "扭矩从轴端进入（未声明输入元件）"
    return {
        "shape": "classic" if classic else "multi_element",
        "elements": elements,
        "source_torque_Nm": src,
        "residual_Nm": residual,
        "closed": abs(residual) <= tol,
        "mode": mode,
        "assumption": assumption,
        "sink_count": len(sinks),
        "sink_total_Nm": sink_total,
        "torque_share_Nm": share,
        "end_torque_from_shaft_end": (mode == "from_end"
                                       or bool(split.get("from_shaft_end"))),
        "overlap": bool(split.get("overlap")),
        "n_elements": len(els),
        # P4d：角色来源 —— auto = 现状（最左=输入）；declared = 用户显式声明
        "role_source": split.get("role_source") or "auto",
        "declared_input_count": split.get("input_count"),
        "power_norm_factor": split.get("power_norm_factor"),
    }


def power_torque_summary(params) -> Dict[str, Any]:
    """传递功率 ↔ 扭矩一致性（SC-011）：torque_value vs 9550·P/n。

    工程常数口径差 7.4e-5（9550 vs 30/π·1000=9549.2966），故判据取 1e-3 相对差。
    """
    try:
        p_kw = float(params.get("Load_power") or 0.0)
        n_rpm = float(params.get("Load_rev") or 0.0)
    except (TypeError, ValueError):
        p_kw = n_rpm = 0.0
    tq = params.get("torque_value")
    out: Dict[str, Any] = {
        "shaft_power_kW": p_kw, "speed_rpm": n_rpm,
        "torque_value_Nm": None if tq is None else float(tq),
        "torque_from_power_Nm": None, "rel_diff": None, "ok": None,
        "constant_note": "扭矩按 9550·P/n 换算（精确值 30/π·1000=9549.2966，相对差 7.4e-5）",
    }
    if p_kw > 0 and n_rpm > 0 and tq is not None:
        t_exp = 9550.0 * p_kw / n_rpm
        t_val = float(tq)
        rel = abs(t_val - t_exp) / max(abs(t_exp), 1e-12) if t_exp else 0.0
        out.update({"torque_from_power_Nm": t_exp, "rel_diff": rel, "ok": rel <= 1e-3})
    return out


# --------------------------------------------------------------------------
# 齿轮带重叠：几何上不可能，但不静默
# --------------------------------------------------------------------------
def gear_band_overlap_warning(params) -> str:
    """两个齿轮的齿宽区间重叠（同一根轴上放不下）时告警；正常返回空串。

    为什么必须有：扭矩模型对**重叠的齿轮带**无法给出物理意义（扭矩该在哪个带里卸
    完？），只能各带各卸。这是输入错（装配位置与齿宽对不上），必须说出来。
    """
    bands = _gear_bands(params)
    hits = []
    for i in range(len(bands)):
        for j in range(i + 1, len(bands)):
            n1, p1, w1 = bands[i]
            n2, p2, w2 = bands[j]
            if p1 - w1 / 2.0 < p2 + w2 / 2.0 - 1e-9 and p2 - w2 / 2.0 < p1 + w1 / 2.0 - 1e-9:
                hits.append(f"{n1}@{p1:g}mm[{p1 - w1 / 2:.2f}, {p1 + w1 / 2:.2f}]"
                            f" 与 {n2}@{p2:g}mm[{p2 - w2 / 2:.2f}, {p2 + w2 / 2:.2f}]")
    if not hits:
        return ""
    return ("【结果不完整】齿轮带重叠（几何上不可能）：" + "；".join(hits)
            + " —— 同一根轴上两个齿轮的齿宽区间不可重叠，请检查装配位置与齿宽。"
              "本次按各自独立元件计算，扭矩分配因此不具物理意义。")


# --------------------------------------------------------------------------
# 齿轮功率一致性（SC-003 / P0-03）：输出功率之和不应大于轴输入功率
# --------------------------------------------------------------------------
def gear_power_sum_warning(gears, shaft_power_kW) -> str:
    """各齿轮给定 power_kW 之和 > 轴输入功率时提示（返回空串 = 一致）。

    说明：本模型的齿轮功率是"该齿轮从轴上带走/带入的功率"。多齿轮时若用户为每个
    齿轮都填了 power_kW，其和超过轴的输入功率在能量上不成立（除非其中有**输入**齿轮
    —— 功率流入轴，本模型 power_kW 无符号区分，无法自动判断）。因此这里按 WARNING
    提示核对（不阻断：多齿轮测试/真实双输出轴都会命中），不静默通过。
    """
    if not gears or shaft_power_kW is None:
        return ""
    specified = [(getattr(g, "name", "") or f"齿轮{i + 1}", g.power_kW)
                 for i, g in enumerate(gears) if getattr(g, "power_kW", None) is not None]
    if not specified:
        return ""
    total = sum(float(p) for _, p in specified)
    limit = float(shaft_power_kW) * (1.0 + 1e-9)
    if total <= limit:
        return ""
    detail = "、".join(f"{n}={p:g}kW" for n, p in specified)
    return (f"齿轮功率之和 ΣP={total:g} kW 超过轴输入功率 {shaft_power_kW:g} kW"
            f"（{detail}）：输出齿轮的功率之和不应大于输入功率（还不含效率损失）；"
            f"若其中有输入齿轮（功率流入）或功率口径不一致，请核对各齿轮的 power_kW。")


# --------------------------------------------------------------------------
# 缺口/连接几何校验：把「计算层 print 了事」的越界提升为入口级 400
# --------------------------------------------------------------------------
def _shaft_spans(params):
    """[(start, end, diameter)] + total_length。"""
    spans = []
    x = 0.0
    for seg in params.get("shaft_segments") or []:
        L = float(seg.get("length") or 0.0)
        spans.append((x, x + L, float(seg.get("diameter") or 0.0)))
        x += L
    return spans, x


def _diameter_at(spans, pos):
    """位置 pos 所在轴段的直径（与 notch 计算器同口径：端点归前一段）。"""
    for a, b, d in spans:
        if a - 1e-9 <= pos <= b + 1e-9:
            return d
    return spans[-1][2] if spans else 0.0


def validate_notch_geometry(params) -> List[Dict[str, str]]:
    """缺口/连接元件的几何必须在轴内，且同组参数必须齐备。

    为什么必须在入口拦：`services/notch_setup.py` 对 setter 的异常只能收集成
    告警（桌面路径还有 GUI 交互，不能抛），而**参数不齐 / 越界的缺口会被静默跳过**，
    用户照样拿到一份"完整"结果，对应的疲劳校核截面却根本没建立。这里把它们
    全部挑出来，按字段返回 400（错误体可带多条）。
    """
    spans, total = _shaft_spans(params)
    if total <= 0 or not spans:
        return []
    errs: List[Dict[str, str]] = []

    def add(field, msg):
        errs.append({"field": field, "code": "business_rule", "message": msg})

    def check_point(field, label, pos):
        if pos < -1e-9 or pos > total + 1e-9:
            add(field, f"{label}位置 {pos:g} mm 超出轴范围 [0, {total:g}]（轴总长 {total:g} mm）")

    def check_span(pos_field, len_field, label, pos, length):
        check_point(pos_field, label + "中心", pos)
        start, end = pos - length / 2.0, pos + length / 2.0
        if start < -1e-9 or end > total + 1e-9:
            add(len_field,
                f"{label}长度 {length:g} mm 使区间 [{start:.2f}, {end:.2f}] 超出轴范围 "
                f"[0, {total:g}]（起/止 = 中心 ∓ 长度/2）")

    def check_group(label, fields, pos_key, length_key=None):
        vals = [(k, float(params.get(k, 0.0) or 0.0)) for k in fields]
        if all(v == 0.0 for _, v in vals):
            return                      # 完全未设置 → 合法（不校核该类缺口）
        missing = [(k, v) for k, v in vals if v <= 0.0]
        if missing:
            detail = "，".join(f"{k}={v:g}" for k, v in vals)
            add(f"notch.{missing[0][0]}",
                f"{label}参数不齐：{detail} —— 同组字段必须全部 > 0，"
                f"否则该缺口不会被建立（不静默跳过）")
            return
        pos = float(params.get(pos_key, 0.0) or 0.0)
        if length_key:
            check_span(f"notch.{pos_key}", f"notch.{length_key}", label,
                       pos, float(params.get(length_key, 0.0) or 0.0))
        else:
            check_point(f"notch.{pos_key}", label, pos)

    if params.get("connections") is not None:
        # ---- ① 声明的连接元件 ----
        for i, c in enumerate(params["connections"]):
            ctype = c.get("type") or c.get("conn_type") or ""
            label = c.get("name") or ctype or f"连接{i + 1}"
            base = f"notch.connections.{i}"
            pos = c.get("position")
            if pos is None:
                add(f"{base}.position",
                    f"连接元件「{label}」缺少中心位置 position（mm）")
                continue
            pos = float(pos)
            if ctype in ("parallel_key", "splined"):
                length = c.get("length")
                if length is None:
                    add(f"{base}.length", f"连接元件「{label}」缺少长度 length（mm）")
                    continue
                check_span(f"{base}.position", f"{base}.length", label, pos, float(length))
            elif ctype == "interference":
                if pos < -1e-9 or pos > total + 1e-9:
                    add(f"{base}.position",
                        f"过盈配合「{label}」位置 {pos:g} mm 超出轴范围 [0, {total:g}]")
    else:
        # ---- ② 旧字段路径（无 connections）：按 key_type 只查当前生效的那组 ----
        key_type = params.get("key_type", "平键")
        if key_type == "平键":
            check_group("平键", ["parallel_key_pos", "parallel_key_len"],
                        "parallel_key_pos", "parallel_key_len")
        else:
            check_group("花键",
                        ["splined_key_pos", "splined_key_len", "splined_key_d",
                         "splined_key_z", "splined_key_b"],
                        "splined_key_pos", "splined_key_len")

    # ---- ③ 其余缺口（不受 connections 影响，两条路径都要查）----
    check_group("U 形缺口", ["u_notch_pos", "u_notch_t", "u_notch_r"], "u_notch_pos")
    check_group("V 形缺口", ["v_notch_pos", "v_notch_t"], "v_notch_pos")
    check_group("矩形缺口",
                ["rect_notch_pos", "rect_notch_t", "rect_notch_m", "rect_notch_r"],
                "rect_notch_pos")
    check_group("横向销孔", ["trans_hole_pos", "trans_hole_r"], "trans_hole_pos")

    # ---- ③ 缺口/销孔的净截面必须仍有几何意义（避免静默 0 面积）----
    u_pos, u_t = params.get("u_notch_pos", 0.0) or 0.0, params.get("u_notch_t", 0.0) or 0.0
    if u_pos > 0 and u_t > 0:
        d = _diameter_at(spans, float(u_pos))
        if 2.0 * float(u_t) >= d > 0:
            add("notch.u_notch_t",
                f"U 形缺口深度 t={u_t:g} mm 过大：2t={2 * u_t:g} ≥ 该处轴径 {d:g} mm")
    v_pos, v_t = params.get("v_notch_pos", 0.0) or 0.0, params.get("v_notch_t", 0.0) or 0.0
    if v_pos > 0 and v_t > 0:
        d = _diameter_at(spans, float(v_pos))
        if 2.0 * float(v_t) >= d > 0:
            add("notch.v_notch_t",
                f"V 形缺口深度 t={v_t:g} mm 过大：2t={2 * v_t:g} ≥ 该处轴径 {d:g} mm")
    r_pos = params.get("rect_notch_pos", 0.0) or 0.0
    r_t = params.get("rect_notch_t", 0.0) or 0.0
    if r_pos > 0 and r_t > 0:
        d = _diameter_at(spans, float(r_pos))
        if 2.0 * float(r_t) >= d > 0:
            add("notch.rect_notch_t",
                f"矩形缺口深度 t={r_t:g} mm 过大：2t={2 * r_t:g} ≥ 该处轴径 {d:g} mm")
    h_pos = params.get("trans_hole_pos", 0.0) or 0.0
    h_r = params.get("trans_hole_r", 0.0) or 0.0
    if h_pos > 0 and h_r > 0:
        d = _diameter_at(spans, float(h_pos))
        if 2.0 * float(h_r) >= d > 0:
            add("notch.trans_hole_r",
                f"横向销孔半径 r={h_r:g} mm 过大：销孔直径 2r={2 * h_r:g} ≥ 该处轴径 {d:g} mm")

    return errs


def validate_torque_roles(params) -> List[Dict[str, str]]:
    """扭矩角色（P4d / 2026-12-27）：≥2 个「输入」、合并后角色冲突 → 入口 400。

    为什么在入口拦：
      · 本模型只有一个扭矩源 T = 9550·P/n，「输入」多于一个无法分配（不是警告级）；
      · 键带被齿轮带包含 = 同一处传递，两个元件声明互相矛盾的角色说明输入有误，
        静默按其中一个算会让扭矩图与用户意图相反。
    角色全部「自动」时本函数不产生任何错误（现状口径完全不动）。
    """
    try:
        gears_info, valid_keys = collect_transfer_bands(params)
        elements, conflicts = merge_transfer_bands(gears_info, valid_keys)
    except Exception:          # noqa: BLE001 — 构造失败留给主计算链报，不在此吞错
        return []
    errs: List[Dict[str, str]] = []

    def add(field, msg):
        errs.append({"field": field, "code": "business_rule", "message": msg})

    for c in conflicts:
        add(c.get("field") or "gears[0].role",
            f"同一处传递的角色冲突：「{c['a']}」={c['role_a']}、「{c['b']}」={c['role_b']}"
            f"（键带落在齿轮带内 = 同一处扭矩传递，不可能既是输入又是输出）；"
            f"请把这两处改成同一角色，或都设为「自动」")
    ins = [e for e in elements if (e.get("declared_role") or "自动") == ROLE_IN]
    if len(ins) > 1:
        names = "、".join(f"{e['name']}@{e['pos']:g}mm" for e in ins)
        for e in ins[1:]:
            add(e.get("_field") or "gears[0].role",
                f"只能有 1 个「输入」元件，当前声明了 {len(ins)} 个（{names}）："
                f"本模型的扭矩源只有一个 T = 9550·P/n，多个输入无法分配；"
                f"请把多余的那个改成「输出」或「自动」")
    return errs


def validate_component_positions(params) -> List[Dict[str, str]]:
    """轴承 / 齿轮 / 外载的位置必须落在轴几何内（统一位置校验）。

    改动前：NDE 轴承 999（轴长 400）照常 200；齿轮体出轴只发一条 warning；
    外载作用点在轴外静默积分 —— 三者都产出「正常结果」。这里统一拦成 400。
    """
    spans, total = _shaft_spans(params)
    if total <= 0 or not spans:
        return []
    errs: List[Dict[str, str]] = []

    def add(field, msg):
        errs.append({"field": field, "code": "business_rule", "message": msg})

    # ① 轴承中心必须在轴范围内
    for side, label in (("DE", "DE 轴承"), ("NDE", "NDE 轴承")):
        pos = params.get(f"{side}_bearing_pos")
        if pos is None:
            continue
        pos = float(pos)
        if pos < -1e-9 or pos > total + 1e-9:
            add(f"bearings.{side}.position",
                f"{label}中心位置 {pos:g} mm 超出轴范围 [0, {total:g}]（轴总长 {total:g} mm）")

    # ② 齿轮：中点与齿轮体 [中点 ∓ b/2] 都要在轴内
    for i, g in enumerate(params.get("gears") or []):
        if isinstance(g, dict):
            pos, b = g.get("position"), g.get("b")
            name = g.get("name") or f"齿轮{i + 1}"
        else:
            pos = getattr(g, "position", None)
            b = getattr(g, "b", 0.0)
            name = getattr(g, "name", "") or f"齿轮{i + 1}"
        if pos is None:
            add(f"gears.{i}.position", f"齿轮「{name}」缺少位置 position（齿轮中点，mm）")
            continue
        pos = float(pos)
        b = float(b or 0.0)
        if pos < -1e-9 or pos > total + 1e-9:
            add(f"gears.{i}.position",
                f"齿轮「{name}」位置 {pos:g} mm 超出轴范围 [0, {total:g}]（轴总长 {total:g} mm）")
            continue
        start, end = pos - b / 2.0, pos + b / 2.0
        if start < -1e-9 or end > total + 1e-9:
            add(f"gears.{i}.position",
                f"齿轮「{name}」齿宽区间 [{start:.2f}, {end:.2f}] mm 超出轴范围 [0, {total:g}]"
                f"（齿轮体 = 中点 ∓ b/2；b={b:g}）")

    # ③ 外载：径向力 / 弯矩的作用点必须在轴内（position 缺失已在 schema 422）
    de_pos = float(params.get("DE_bearing_pos") or 0.0)
    for i, l in enumerate(params.get("ext_loads") or []):
        if isinstance(l, dict):
            lt, pos = l.get("load_type"), l.get("position")
        else:
            lt, pos = getattr(l, "load_type", None), getattr(l, "position", None)
        lt = getattr(lt, "value", lt)
        if lt == "axial":
            continue
        if lt not in ("radial", "moment"):
            continue
        what = "径向力" if lt == "radial" else "弯矩"
        if pos is None:
            add(f"ext_loads.{i}.position", f"外部{what}缺少作用点 position（mm）")
            continue
        pos = float(pos)
        if pos < -1e-9 or pos > total + 1e-9:
            add(f"ext_loads.{i}.position",
                f"外部{what}作用点 {pos:g} mm 超出轴范围 [0, {total:g}]"
                f"（轴总长 {total:g} mm）")
            continue
        if lt == "moment" and pos >= de_pos:
            # 与 services/params.validate_params 同一条业务规则，这里给到字段定位
            add(f"ext_loads.{i}.position", "外部弯矩作用点位置必须小于DE轴承受力点位置")

    return errs


# --------------------------------------------------------------------------
# 轴承：物理安装空间 / 派生支点 / 固定-浮动组合（SC-006 / P1-01）
# --------------------------------------------------------------------------
SUPPORTED_FIXING_COMBOS = (("单侧固定", "单侧固定"),
                           ("双侧固定", "浮动"),
                           ("浮动", "双侧固定"))


def bearing_support_table(params) -> List[Dict[str, Any]]:
    """轴承中心 vs 实际计算支点（两者都展示，含压力中心距 a 与偏移）。"""
    out = []
    for side in ("DE", "NDE"):
        center = params.get(f"{side}_bearing_pos")
        if center is None:
            continue
        group = params.get(f"{side}_bearing_group")
        mounting = params.get(f"{side}_bearing_mounting")
        offset = bearing_fulcrum_offset(params, side)
        a = bearing_pressure_center_a(params, side) if group in ("圆锥滚子轴承", "角接触球轴承") else None
        out.append({
            "side": side,
            "group": group,
            "mounting": mounting,
            "mounting_style": params.get(f"{side}_bearing_mountingstyle"),
            "center": float(center),
            "T": float(params.get(f"{side}_bearing_T") or 0.0),
            "a": a,
            "offset": offset,
            "fulcrum": float(center) + offset,
        })
    return out


def bearing_space_notes(params) -> List[Dict[str, Any]]:
    """轴承物理安装空间提示（WARNING，不阻断；SC-006）。

    轴承宽度 T 的安装区间 = 中心 ∓ T/2。区间超出轴端时**不硬拒**：轴端轴承的
    T 含外圈/密封宽度，轴颈通常只到内圈（B ≤ T），外缘少量探出轴端在结构上可接受
    —— 金标 S0（总长 322.82、NDE 中心 312.7、T 26.25 → 外缘 325.82）就是这种情形。
    但它必须**报出来**（用户要能判断轴承座/轴肩是否真放得下）。
    """
    spans, total = _shaft_spans(params)
    notes: List[Dict[str, Any]] = []
    if total <= 0 or not spans:
        return notes
    for side, label in (("DE", "DE 轴承"), ("NDE", "NDE 轴承")):
        center = params.get(f"{side}_bearing_pos")
        if center is None:
            continue
        center = float(center)
        T = float(params.get(f"{side}_bearing_T") or 0.0)
        if T <= 0:
            continue
        lo, hi = center - T / 2.0, center + T / 2.0
        if lo < -1e-9 or hi > total + 1e-9:
            over = max(-lo, hi - total, 0.0)
            notes.append({
                "side": side,
                "code": "BEARING_SPACE_OVERHANG",
                "severity": "WARNING",
                "field": f"bearings.{side}.T",
                "message": (
                    f"{label}宽 T={T:g} mm：安装区间 [{lo:.2f}, {hi:.2f}] mm 超出轴范围 "
                    f"[0, {total:g}]（探出轴端 {over:.2f} mm，区间 = 中心 ∓ T/2）—— "
                    f"请确认轴承座/轴肩空间是否足够"),
            })
    return notes


def material_diameter_notes(params) -> List[Dict[str, Any]]:
    """材料有效直径区间提示（SC-009，WARNING，不阻断）。

    内置材料表里的每组强度数值对应一个**有效直径区间**（DIN 743-3 表格行的适用范围）。
    超出上限时强度数值不再有标准依据 → 报 WARNING 让用户核对，而不是照算不误。
    这里用**最大轴段外径**作保守代理（拿到 d_eff 口径需要走完尺寸效应链，这里只做提示）。
    自定义材料（custom_material）没有区间元数据 → 跳过。
    """
    notes: List[Dict[str, Any]] = []
    code = params.get("material")
    if params.get("custom_material") or not code:
        return notes
    try:
        from utils.material_data import get_material_metadata
        meta = get_material_metadata(code) or {}
    except Exception:  # noqa: BLE001
        return notes
    dmax = meta.get("d_eff_max")
    dmin = meta.get("d_eff_min")
    if not isinstance(dmax, (int, float)):
        return notes
    segs = params.get("shaft_segments") or []
    ds = []
    for s in segs:
        try:
            ds.append(float(s.get("diameter") or 0.0))
        except (TypeError, ValueError):
            pass
    if not ds:
        return notes
    d_max = max(ds)
    if d_max > float(dmax) + 1e-9:
        notes.append({
            "code": "MATERIAL_DIA_OUT_OF_RANGE",
            "severity": "WARNING",
            "field": "shaft.material",
            "message": (
                f"材料「{code}」的有效直径区间为 [{dmin:g}, {dmax:g}] mm，"
                f"而轴最大直径 {d_max:g} mm 超出上限 —— 该区间外强度数值无标准依据，"
                f"请核对选用牌号/热处理状态（或改用 custom_material 显式给出强度）"),
        })
    return notes


def validate_bearing_geometry(params) -> List[Dict[str, str]]:
    """轴承派生支点必须落在轴几何内，且两支点顺序不能反（400，字段定位）。

    改动前只查了"轴承中心在轴内"：压力中心偏移后支点跑到轴外、或 DE 支点被偏移推到
    NDE 之后，都能照常算出结果。宽度越界（探出轴端）只作提示，见 bearing_space_notes。
    """
    spans, total = _shaft_spans(params)
    if total <= 0 or not spans:
        return []
    errs: List[Dict[str, str]] = []

    def add(field, msg):
        errs.append({"field": field, "code": "business_rule", "message": msg})

    fulcrums = {}
    for side, label in (("DE", "DE 轴承"), ("NDE", "NDE 轴承")):
        center = params.get(f"{side}_bearing_pos")
        if center is None:
            continue
        center = float(center)
        offset = bearing_fulcrum_offset(params, side)
        fulcrum = center + offset
        if center < -1e-9 or center > total + 1e-9:
            # 中心本身越界已由 validate_component_positions 报（bearings.*.position），
            # 不再级联派生支点错误（字段数会被多条噪声灌满、也不是用户要改的第一处）
            continue
        fulcrums[side] = (center, offset, fulcrum)
        if fulcrum < -1e-9 or fulcrum > total + 1e-9:
            group = params.get(f"{side}_bearing_group")
            a_field = "a_ball" if group == "角接触球轴承" else "a"
            add(f"bearings.{side}.{a_field}",
                f"{label}计算支点 x={fulcrum:.2f} mm 超出轴范围 [0, {total:g}]"
                f"（中心 {center:g} + 偏移 {offset:+g}；偏移 = ±(a − T/2)，"
                f"由压力中心距与安装方式决定）")

    if "DE" in fulcrums and "NDE" in fulcrums:
        de_c, de_off, de_f = fulcrums["DE"]
        nde_c, nde_off, nde_f = fulcrums["NDE"]
        # 中心本身反序（DE 中心 ≥ NDE 中心）由 validate_params 给原业务文案；这里只查
        # "中心顺序对、但偏移把支点推到反序" 的新情形。
        if de_c < nde_c and de_f >= nde_f:
            add("bearings.NDE.position",
                f"计算支点反序：DE 支点 x={de_f:.2f} ≥ NDE 支点 x={nde_f:.2f}"
                f"（DE 中心 {de_c:g} 偏移 {de_off:+g}；NDE 中心 {nde_c:g} 偏移 {nde_off:+g}）。"
                f"请检查轴承位置、压力中心距 a / a_ball 与安装方式（正装/反装）")
    return errs


# --------------------------------------------------------------------------
# 执行
# --------------------------------------------------------------------------
def run_calculation(req) -> Tuple[Dict[str, Any], List[str], float]:
    """执行一次完整计算。返回 (响应体字段, warnings, 耗时秒)。

    计算完整性（SC-005 / P0-05）：维护一份 CalculationDiagnostics：
      · 必需阶段（载荷归一/支反力/弯矩/扭矩/应力/材料/缺口接线/安全系数）失败 →
        ERROR → calculation_status="partial"、ok=false（HTTP 仍 200，核心结果照给，
        但前端必须显著标注不完整）；
      · 辅助阶段（图表）失败或告警 → WARNING，不降级整体状态；
      · 用户口径提示（未声明键 / 齿轮座未声明连接 / 扭矩等分 / 功率和超输入）→
        WARNING（不降级，但每条明确写清哪个校核截面没参与计算）。
    核心计算链抛异常时仍走 400（输入/参数错误）——不会产出"failed"响应体。
    """
    t0 = time.perf_counter()
    diag = CalculationDiagnostics()

    params = build_params(req)

    # 入口几何校验（位置 + 缺口/连接）：放在 validate_params 之前，越界项能给到具体字段。
    # 改动前这些非法位置会照常算出「正常结果」：轴承/外载在轴外静默积分、齿轮体出轴只发
    # warning（见 validate_component_positions / validate_notch_geometry 注释）。
    geom_errors = (validate_component_positions(params) + validate_notch_geometry(params)
                   + validate_bearing_geometry(params) + validate_torque_roles(params))
    if geom_errors:
        raise CalcError(geom_errors[0]["message"], field=geom_errors[0]["field"],
                        errors=geom_errors)
    diag.stage("input_validation", "ok")

    # 业务规则校验（与桌面版同一份规则）
    try:
        validate_params(params)
    except (KeyError, ValueError) as e:
        raise CalcError(str(e), field="params") from e

    # 逐请求隔离的告警收集（contextvars，多 worker/线程安全）
    warnings: List[str] = []

    def _collect(title: str, message: str) -> None:
        warnings.append(f"{title}: {message}")

    # 放最前面：这是"结果不可用"级别的提示，不该被后面的细节告警盖住。
    _overlap = gear_band_overlap_warning(params)
    if _overlap:
        warnings.append(_overlap)
        diag.add("GEAR_BAND_OVERLAP", "ERROR", "geometry", _overlap)
    _conn = connection_warning(params)
    if _conn:
        warnings.append(_conn)
    for _note in connection_notes(params):
        diag.add(_note["code"], _note["severity"], _note["stage"], _note["message"])
    _psum = gear_power_sum_warning(list(getattr(req, "gears", None) or []),
                                   getattr(req.shaft, "power_kW", None))
    if _psum:
        warnings.append(_psum)
        diag.add("GEAR_POWER_SUM_EXCEEDS_SHAFT", "WARNING", "gear_params", _psum)

    # 固定-浮动组合（SC-006）：轴向力分配器只实现了 SUPPORTED_FIXING_COMBOS；
    # 其它组合会静默落进 "默认情况" → Fa=0，必须报出来而不是当正常结果。
    _combo = (params.get("DE_bearing_mountingstyle"), params.get("NDE_bearing_mountingstyle"))
    if _combo not in SUPPORTED_FIXING_COMBOS:
        msg = (f"轴承固定方式组合（DE={_combo[0]}，NDE={_combo[1]}）未建模："
               f"轴向力分配只支持 " + "、".join(f"{a}+{b}" for a, b in SUPPORTED_FIXING_COMBOS)
               + "；其它组合按 Fa=0 处理（轴向力结果不可信）")
        warnings.append("【结果不完整】" + msg)
        diag.add("BEARING_FIXING_COMBO_UNSUPPORTED", "ERROR", "bearing_support", msg,
                 field="bearings.NDE.mounting_style")

    # 材料有效直径区间（SC-009）：超出内置表区间 → WARNING（不阻断）
    for _note in material_diameter_notes(params):
        warnings.append("【材料】" + _note["message"])
        diag.add(_note["code"], _note["severity"], "material",
                 _note["message"], field=_note.get("field"))

    # 轴承物理安装空间提示（SC-006）：宽度区间探出轴端 → WARNING（不阻断，金标 S0 即此情形）
    for _note in bearing_space_notes(params):
        warnings.append("【安装空间】" + _note["message"])
        diag.add(_note["code"], _note["severity"], "bearing_support",
                 _note["message"], field=_note.get("field"))

    notify.set_error_handler(_collect)
    try:
        chain = CalculatorChain()          # ← 每请求一套实例，绝不共享
        try:
            params, chain = run_core(params, chain=chain, diagnostics=diag)
        except ValueError:
            diag.stage("core", "error")
            raise

        # 缺口接线 + 7 类安全系数（DIN 743 校核主结果）
        # 注：缺口接线由 run_safety_factors 内部完成（那里先 set_axis_geometry 再
        # apply_notch_settings —— 旧代码在 service 里先调一次 apply，当时轴段几何还是空，
        # 每次请求都"设置失败"并只打印。去掉冗余调用，失败项改走 setup_errors → warnings。）
        setup_errors: List[str] = []
        try:
            safety = run_safety_factors(
                params=params,
                notch_data=params,
                notch_calculator=chain.notch_calculator,
                stress_calculator=chain.stress_calculator,
                shaft_calculator=chain.shaft_calculator,
                setup_errors=setup_errors,
            )
        except Exception as e:  # noqa: BLE001  缺口/安全系数失败不应丢掉核心结果
            msg = f"安全系数计算失败: {e}"
            warnings.append(msg)
            diag.add("SAFETY_FACTORS_FAILED", "ERROR", "safety_factors",
                     msg + "（本次没有可信的疲劳安全系数）")
            safety = {}
        else:
            diag.stage("safety_factors", "ok")
        if setup_errors:
            _setup_msg = ("缺口/连接设置失败，对应校核截面未建立：" + "；".join(setup_errors))
            warnings.append("【结果不完整】" + _setup_msg)
            diag.add("NOTCH_SETUP_FAILED", "ERROR", "notch_setup",
                     _setup_msg + "（这些校核截面未参与本次安全系数计算）", field="notch")
        else:
            diag.stage("notch_setup", "ok")
        params["safety_factors"] = safety
    finally:
        notify.set_error_handler(None)

    # 载荷谱（DIN 743-4 / Miner-extended）：可选块。
    # 谱层**只读**既有链路 —— 按分箱比例复制基准工况再各跑一次，
    # 绝不改写载荷/缺口/应力任何中间量（门 25 断言单箱退化逐位一致）。
    spectrum_result: Dict[str, Any] = {}
    _spec_req = getattr(req, "spectrum", None)
    if _spec_req is not None and _spec_req.enabled:
        if not _spec_req.bins:
            raise CalcError("载荷谱已启用但分箱为空：至少需要 1 个分箱（建议 3~8 箱）",
                            field="spectrum.bins")
        _dumped = _spec_req.model_dump()
        try:
            spectrum_result = run_spectrum(
                lambda: build_params(req),
                {"bins": _dumped.get("bins") or [],
                 "options": {k: v for k, v in _dumped.items() if k not in ("bins", "enabled")}},
                warning_sink=warnings.append)
            diag.stage("spectrum", "ok")
        except SpectrumError as e:
            # 谱输入不完整属于"必须说清"的用户输入错误 → 结构化报错，不降级成告警
            raise CalcError(str(e), field=getattr(e, "field", "spectrum")) from e
        except Exception as e:  # noqa: BLE001
            msg = f"载荷谱计算失败: {type(e).__name__}: {e}"
            warnings.append(msg)
            diag.add("SPECTRUM_FAILED", "ERROR", "spectrum",
                     msg + "（本次没有载荷谱校核结果）")
    else:
        diag.stage("spectrum", "skipped")

    # 扭矩分配口径（P4c）：只有"多个输出元件"时才有分配假设，必须在跑完
    # torque_diagram 之后才能判断，所以放在这里而不是开头。
    _split = torque_split_warning(params)
    if _split:
        warnings.append(_split)
        if _split.startswith("【结果不完整】"):
            diag.add("TORQUE_NOT_CLOSED", "ERROR", "torque", _split)
        else:
            diag.add("TORQUE_SPLIT_ASSUMPTION", "WARNING", "torque", _split)

    # 图表数据（W3）：弯矩/挠度曲线 + 危险截面摘要。单条失败不影响主结果。
    try:
        diagrams, diagram_warnings = build_diagrams(params, chain)
        warnings.extend(diagram_warnings)
        if diagram_warnings:
            diag.add("DIAGRAM_WARNINGS", "WARNING", "diagrams",
                     "；".join(diagram_warnings))
        diag.stage("diagrams", "ok")
    except Exception as e:  # noqa: BLE001
        msg = f"图表数据计算失败: {type(e).__name__}: {e}"
        warnings.append(msg)
        diag.add("DIAGRAMS_FAILED", "WARNING", "diagrams", msg)
        diagrams = {}

    elapsed = time.perf_counter() - t0

    # 独立力学平衡诊断（SC-007 / P1-02）：用"结果量"（支反力/轴承轴向力/扭矩/挠度）
    # 与输入载荷重新核对平衡。每项残差都进诊断：通过=INFO；超差：阻断项=ERROR→partial，
    # 披露项（严格静力口径的弯矩）=WARNING。诊断自身异常不丢主结果。
    eq_checks, eq_summary = [], {}
    try:
        eq_checks, eq_summary = check_equilibrium(params, diagrams)
        for c in eq_checks:
            if c.get("blocking", True):
                sev = "INFO" if c["ok"] else "ERROR"
            else:
                sev = "INFO" if c["ok"] else "WARNING"
            diag.add(c["code"], sev, "equilibrium", c["message"],
                     field=(None if c["ok"] else "results." + c["code"]))
    except Exception as e:  # noqa: BLE001
        warnings.append(f"力学平衡诊断失败: {type(e).__name__}: {e}")
        diag.add("EQUILIBRIUM_CHECK_FAILED", "WARNING", "equilibrium",
                 f"力学平衡诊断失败: {type(e).__name__}: {e}")

    # SC-018：追溯块（版本/标准/result_id/输入哈希/危险截面）
    try:
        prov = _prov.build(req, params, safety, warnings, diag.as_list())
    except Exception as e:  # noqa: BLE001  追溯失败不能影响计算
        warnings.append(f"计算追溯信息生成失败: {type(e).__name__}: {e}")
        prov = {"result_id": "", "error": f"{type(e).__name__}: {e}"}

    payload = {
        "calculation_status": diag.status,
        "diagnostics": diag.as_list(),
        "results": serialize_results(params),
        # 与 results 用同一套「非有限浮点 → 字符串」口径。若直接交原始 float，
        # Pydantic 会把 inf 静默序列化成 null，丢失"无穷安全"与"未计算"的区分。
        "safety_factors": plain(safety or {}),
        "loads": serialize_loads(params),
        "diagrams": diagrams,
        "warnings": warnings,
        # 与 safety_factors 同一套「非有限浮点 → 字符串」口径（复合 S 可能是 inf）
        "spectrum": plain(spectrum_result or {}),
        "meta": {
            "elapsed_ms": round(elapsed * 1000, 3),
            "safety_factor_count": len(safety or {}),
            "gears": len(params.get("gears", [])),
            "ext_loads": len(params.get("ext_loads", [])),
            "spectrum_bins": len(spectrum_result.get("bins", [])) if spectrum_result else 0,
            "stages": diag.stages(),
            "diagnostic_errors": len(diag.errors()),
            "bearings": bearing_support_table(params),
            "equilibrium": eq_summary,
            # SC-011：多载荷/扭矩闭合的结构化说明（角色、分配规则、闭合与否、残差）
            "torque_model": torque_model_summary(params),
            "power_torque": power_torque_summary(params),
            "sign_convention": load_sign_convention(),
            # SC-018：计算追溯（版本 / 标准 / 时间 / result_id / 输入哈希 / 危险截面）
            "provenance": prov,
        },
    }
    # SC-018：把「输入快照 + 追溯 + 结果」落盘（失败不影响计算），供 GET /api/report/{id} 取回
    try:
        rp = _prov.store(req, payload, prov)
    except Exception as e:  # noqa: BLE001  落盘失败绝不能把计算结果带崩
        rp = ""
        warnings.append(f"计算报告落盘失败: {type(e).__name__}: {e}")
    if rp:
        payload["meta"]["provenance"]["report_file"] = rp
    return payload, warnings, elapsed
