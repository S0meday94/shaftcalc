# backend/app/schemas.py
"""
API 请求/响应契约（W1）

设计原则（《Web化改造设计文档》§4）：
  - 顶层**分层结构化**，字段名对齐工程语义（mm / N / N·m / kW / r/min，统一 SI 习惯）；
  - 服务层再翻译成计算模块消费的扁平 params 字典（老代码的键名不变）；
  - `legacy_params` 兜底：旧工程文件（扁平字典）可原样灌入导入。

校验：字段级约束交给 Pydantic（越界/类型错在进计算层前被拦截），
业务规则交给 `services.params.validate_params`。
"""

import math
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from utils.material_data import MATERIAL_REQUIRED_KEYS, MATERIALS

BearingGroup = Literal["圆锥滚子轴承", "深沟球轴承", "角接触球轴承", "圆柱滚子轴承", "球面滚子轴承"]
Mounting = Literal["正装", "反装"]
MountingStyle = Literal["单侧固定", "双侧固定", "浮动"]
Rotation = Literal["顺时针", "逆时针"]
Handedness = Literal["右旋", "左旋"]
StressType = Literal["常量", "交变", "脉动"]
KeyType = Literal["平键", "花键"]
LoadKind = Literal["radial", "axial", "moment"]
# 扭矩角色（P4d / 2026-12-27）：元件从轴上「带入」还是「带走」扭矩。
#   自动 = 现状口径（合并后位置最左 = 输入，其余 = 输出）
#   输入 = 该元件把扭矩带进轴（+T）；输出 = 从轴带走（受扭取出）
PowerRole = Literal["自动", "输入", "输出"]

# SC-016（2026-12-27）：请求规模上限（资源限制）。超限 → 422（字段定位到对应数组），
# 不让畸形请求把线程池 / 内存 / FEM 资源吃光。数值取"工程上远够用"的量级：
#   齿轮 12 / 外载 30 / 连接元件 12 / 载荷谱分箱 200 / 轴段 50。
MAX_GEARS = 12
MAX_EXT_LOADS = 30
MAX_CONNECTIONS = 12
MAX_SPECTRUM_BINS = 200
MAX_SHAFT_SEGMENTS = 50

# 非有限浮点的字符串写法（前端/JSON 里可能以字符串形态进来，必须一并拒掉）
_NONFINITE_TOKENS = frozenset(
    ("nan", "+nan", "-nan", "inf", "+inf", "-inf",
     "infinity", "+infinity", "-infinity"))


class FiniteInputModel(BaseModel):
    """所有输入模型的基类：禁止 NaN / ±Infinity 进入计算链（SC-001 / P0-01）。

    为什么必须：JSON 标准本身不允许 NaN/Infinity，但 Python 的 json 解析器**默认接受**
    字面量 `NaN` / `Infinity`，FastAPI 也照单全收；`allow_inf_nan=False` 让 Pydantic 在
    解析阶段就按 `finite_number` 拒掉（含字符串 "NaN"/"Infinity" 形态）。
    没有它时 NaN 能绕过范围判断（`NaN < 5` 为 False、`NaN > 5` 也为 False），一路流进
    计算核心，最后返回一串 NaN 结果却仍是 200 / ok=true。

    `extra="forbid"` 沿用原各模型的严格模式（子类若再写 model_config，Pydantic 会按
    MRO 合并，不会把 allow_inf_nan 冲掉）。
    """

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


def _first_non_finite(value, path: str = ""):
    """递归查找第一个非有限数值 / 非有限字符串；返回 (路径, 值) 或 None。

    legacy_params 是自由字典（`Dict[str, Any]`），Pydantic 不会递归校验它的内容，
    所以必须自己走一遍：嵌套 list/dict、float、以及 "NaN"/"Infinity" 字符串。
    """
    if isinstance(value, float):
        if not math.isfinite(value):
            return (path or "<root>", value)
        return None
    if isinstance(value, str):
        if value.strip().lower() in _NONFINITE_TOKENS:
            return (path or "<root>", value)
        return None
    if isinstance(value, dict):
        for k, v in value.items():
            hit = _first_non_finite(v, f"{path}.{k}" if path else str(k))
            if hit:
                return hit
    elif isinstance(value, (list, tuple)):
        for i, v in enumerate(value):
            hit = _first_non_finite(v, f"{path}[{i}]")
            if hit:
                return hit
    return None


class ShaftSegment(FiniteInputModel):
    """轴段（mm）"""
    model_config = ConfigDict(extra="forbid")
    length: float = Field(gt=0, description="轴段长度 (mm)")
    diameter: float = Field(gt=0, description="轴段直径 (mm)")
    inner: float = Field(default=0.0, ge=0, description="内径 (mm)，实心为 0")
    deff: float = Field(default=0.0, ge=0, description="热处理相关直径 d_eff (mm)")
    Rz: float = Field(default=25.0, ge=0, description="表面粗糙度 Rz (μm)")

    @model_validator(mode="after")
    def _check_inner_lt_diameter(self):
        """空心轴几何校验：0 ≤ inner < diameter（实心轴 inner=0）。

        改动前 `calculate_shaft_section_properties` 在 inner ≥ d 时把内径静默置 0，
        即把用户写错的空心轴**悄悄当成实心轴**继续算（截面偏大 → 应力偏小 → 偏危险）。
        这里直接拒绝，不再自动回退（见 tests/test_input_validation_and_hole.py）。
        """
        if self.inner >= self.diameter:
            raise ValueError(
                f"轴段内径 inner={self.inner:g} mm 必须小于外径 diameter={self.diameter:g} mm"
                f"（要求 0 ≤ inner < diameter；实心轴 inner=0）")
        return self


class CustomMaterialInput(FiniteInputModel):
    """自定义材料强度数据（SC-002 / P0-02）。

    规则：未知材料代号**拒绝计算**（不再静默回退成"全零强度"）；要用库里没有的材料，
    必须显式填这套强度参数（单位 MPa，全部 > 0），不走"按材料名猜"。
    这是独立输入模型 —— 名字只作标签，强度一律以这里填的数为准。
    """
    name: str = Field(default="", description="材料名称/牌号（仅展示）")
    standard: str = Field(default="", description="材料标准（自定义材料的出处，可选）")
    heat_treatment: str = Field(default="", description="热处理状态（如 调质/正火/渗碳，可选）")
    source: str = Field(default="", description="数据来源（自定义材料须自查来源，可选）")
    sigma_B: float = Field(gt=0, description="抗拉强度 σ_B (MPa)")
    sigma_S: float = Field(gt=0, description="屈服强度 σ_S (MPa)")
    sigma_zdW: float = Field(gt=0, description="拉压疲劳极限 σ_zdW (MPa)")
    sigma_bW: float = Field(gt=0, description="弯曲疲劳极限 σ_bW (MPa)")
    tau_tW: float = Field(gt=0, description="扭转疲劳极限 τ_tW (MPa)")

    @model_validator(mode="after")
    def _check_strength_order(self):
        if self.sigma_S > self.sigma_B:
            raise ValueError(
                f"屈服强度 σ_S={self.sigma_S:g} MPa 不得大于抗拉强度 σ_B={self.sigma_B:g} MPa")
        return self


class ShaftInput(FiniteInputModel):
    """轴 + 工况"""
    model_config = ConfigDict(extra="forbid")
    # 顺序有讲究：custom_material 必须排在 material 之前 ——
    # material 的校验器要读 info.data["custom_material"] 来决定"是否走自定义材料"，
    # 且字段级错误要定位到 shaft.material（model_validator 只能给到 shaft）。
    custom_material: Optional[CustomMaterialInput] = Field(
        default=None,
        description="自定义材料强度数据（不填则 material 必须是内置材料库中的代号）")
    material: str = Field(default="2C45", description="材料代号，见 /api/materials；自定义材料时仅作标签")
    power_kW: float = Field(gt=0, description="传递功率 (kW)")
    speed_rpm: float = Field(gt=0, description="转速 (r/min)")
    direction: Rotation = Field(default="顺时针", description="转向（决定齿轮切向力符号）")
    # SC-016（2026-12-27）：数量上限 —— 一个畸形请求不许把线程池/内存吃光
    segments: List[ShaftSegment] = Field(min_length=1, max_length=MAX_SHAFT_SEGMENTS,
                                         description="自 DE 端起的轴段列表")

    @field_validator("material")
    @classmethod
    def _check_material(cls, value, info):
        """材料白名单 + 强度参数必须为正（SC-002 / P0-02）。

        改动前：未知材料代号在 `shaft_material_properties` 里拿不到就静默回退成
        `{sigma_B: 0, sigma_S: 0, ...}` —— 全部强度为零，安全系数要么 0 要么除零，
        API 却照样 200 / ok=true。现在入口直接 422（field=shaft.material）。
        """
        if info.data.get("custom_material") is not None:
            return value                     # 自定义材料：强度以 custom_material 为准
        props = MATERIALS.get(value)
        if props is None:
            raise ValueError(
                f"未知材料代号「{value}」：不在内置材料库中（可用材料见 GET /api/materials）；"
                f"自定义材料请改用 custom_material 输入强度参数")
        bad = [k for k in MATERIAL_REQUIRED_KEYS
               if not (isinstance(props.get(k), (int, float)) and props[k] > 0)]
        if bad:
            raise ValueError(
                f"材料「{value}」的强度参数缺失或非正：{', '.join(bad)}"
                f"（必需：{', '.join(MATERIAL_REQUIRED_KEYS)}，全部 > 0 MPa）")
        if props["sigma_S"] > props["sigma_B"]:
            raise ValueError(
                f"材料「{value}」的 σ_S={props['sigma_S']} MPa 不得大于 σ_B={props['sigma_B']} MPa")
        return value


class BearingInput(FiniteInputModel):
    """单侧轴承"""
    model_config = ConfigDict(extra="forbid")
    position: float = Field(description="轴承中心位置 (mm)")
    group: BearingGroup = Field(default="圆锥滚子轴承", description="轴承类型")
    mounting: Mounting = Field(default="正装", description="安装方式")
    mounting_style: MountingStyle = Field(default="单侧固定", description="轴向固定方式")
    T: float = Field(default=26.25, gt=0, description="轴承宽度 T (mm)")
    a: float = Field(default=25.0, ge=0, description="圆锥滚子轴承压力中心距 a (mm)")
    e: float = Field(default=0.42, ge=0, description="判断系数 e")
    Y: float = Field(default=1.43, gt=0, description="轴向系数 Y")
    a_ball: float = Field(default=25.0, ge=0, description="角接触球轴承压力中心距 a (mm)")
    R: float = Field(default=0.5, ge=0, description="角接触球轴承附加轴向力系数 R")


class BearingsInput(FiniteInputModel):
    model_config = ConfigDict(extra="forbid")
    DE: BearingInput = Field(description="DE 端（驱动端）轴承")
    NDE: BearingInput = Field(description="NDE 端（非驱动端）轴承")


class GearInput(FiniteInputModel):
    """齿轮载荷（列表模型，建议① 的 gears）"""
    model_config = ConfigDict(extra="forbid")
    name: str = Field(default="齿轮1")
    position: float = Field(description="齿轮中点位置 (mm)（= 合力点；齿轮体 = position ∓ 0.5·b）")
    z: int = Field(gt=0, description="齿数")
    mn: float = Field(gt=0, description="法向模数")
    alpha_n: float = Field(default=20.0, gt=0, le=45, description="法向压力角 α_n (deg)")
    beta_n: float = Field(default=15.0, ge=0.0, le=45.0,
                          description="螺旋角 β_n (deg，非负；旋向由 hand 表示，故此处不接受负值) "
                                      "0 = 直齿；支持范围 0~45°")
    b: float = Field(default=52.0, gt=0, description="齿宽 (mm)")
    hand: Handedness = Field(default="右旋", description="齿轮旋向（决定轴向力符号）")
    power_kW: Optional[float] = Field(default=None, gt=0,
                                      description="该齿轮输出功率 (kW)；不填 = 按等分口径处理（给出诊断提示）")
    role: PowerRole = Field(
        default="自动",
        description="扭矩角色：自动（现状：合并后位置最左 = 输入）/ 输入（把扭矩带进轴，+T）"
                    " / 输出（从轴带走扭矩）。只要任一元件选了输入或输出，整根轴按显式角色算")

    @field_validator("power_kW", mode="before")
    @classmethod
    def _blank_power_to_none(cls, v):
        """空串视同未填（前端清空数字框会传 ""；旧草稿也可能带空串）。"""
        if isinstance(v, str) and v.strip() == "":
            return None
        return v


class ExtLoadInput(FiniteInputModel):
    """外部载荷（联轴器/带轮/弯矩等）。

    单位与符号约定（SC-004 / P0-04）：
      · magnitude **必填**（不再默认 0）—— 忘记填载荷大小时必须 422，而不是被当成
        "零载荷"继续算出一份看似正常的报告；要表达"没有载荷"请显式填 0 或不写这条载荷。
      · radial：径向力，单位 **N**；正负号表示作用方向（负值 = 反向，支反力/弯矩随之反号）。
        必须给 position（mm）。
      · axial ：轴向力，单位 **N**；与齿轮轴向力同向为正（叠加进 ΣFa），负值反向；不需要 position。
      · moment：集中弯矩，单位 **N·m**（内部 ×1000 转 N·mm）；正负号表示转向；必须给 position。
    """
    model_config = ConfigDict(extra="forbid")
    type: LoadKind
    position: Optional[float] = Field(default=None, description="作用点 x (mm)；轴向力无位置")
    magnitude: float = Field(description="载荷大小，单位由 type 决定（径向力 N / 轴向力 N / 弯矩 N·m）；必填，可显式填 0")
    name: str = Field(default="")

    @field_validator("position", mode="before")
    @classmethod
    def _blank_position_to_none(cls, v):
        """空字符串视同未填（前端清空数字输入框会传 ""）。"""
        if isinstance(v, str) and v.strip() == "":
            return None
        return v

    @model_validator(mode="after")
    def _require_position_by_type(self):
        """径向力 / 弯矩的条件必填：必须有作用点 position（轴向力不需要）。

        改动前 position 缺省 None 会被 service.build_params 落成 0.0（弯矩连告警都没有），
        径向力则在支反力积分里抛 TypeError 后被降级成一条 warning，接口仍返回
        200 / ok=true —— 计算链实际已经断了。现在直接 422（字段定位到该条外载）。
        """
        if self.type in ("radial", "moment") and self.position is None:
            what = "径向力" if self.type == "radial" else "弯矩"
            raise ValueError(
                f"外部{what}（type={self.type}）必须给出作用点 position（mm）"
                f"；只有轴向力（axial）可以不给位置")
        return self


class ConnectionInput(FiniteInputModel):
    """连接元件（P4b）：**只有用户声明了的才校核**，不做任何默认。
    （绝不因"某处有齿轮"就默认那里是平键 —— 位置一律以 position 为准。）
    """
    model_config = ConfigDict(extra="forbid")
    type: Literal["none", "parallel_key", "splined", "interference"] = "none"
    position: Optional[float] = Field(default=None, gt=0, description="连接中心 (mm)")
    length: Optional[float] = Field(default=None, gt=0, description="键/花键轴向长度 (mm)")
    name: str = ""
    attached_to: str = Field(default="", description="关联的载荷元件名（仅展示，不参与计算）")
    # 花键专用
    dBK: float = 0.0
    z: int = 0
    b: float = 0.0
    role: PowerRole = Field(
        default="自动",
        description="扭矩角色：自动 / 输入（把扭矩带进轴）/ 输出（从轴带走扭矩）。"
                    "与齿轮同口径；键带被齿轮带包含（同一处传递）时两者角色必须一致")

    @model_validator(mode="after")
    def _check_fields_by_type(self):
        """按连接类型做交叉校验（位置/长度/花键参数不得留空）。

        改动前 schema 对这些字段全是 Optional/默认 0：缺字段也能过校验，直到
        `set_parallel_keys` / `set_splined_keys` 在计算层抛异常 —— 而计算层只
        `print` 了事，用户照样拿到"计算结果"，对应的疲劳校核截面却根本没建立。
        现在在入口就把缺项按字段拒掉（422，字段定位到 notch.connections[i]）。
        轴范围内的越界（中心 ∓ 长度/2）由 service.py 的几何校验给 400。
        """
        label = self.name or self.type
        if self.type in ("parallel_key", "splined"):
            missing = []
            if self.position is None:
                missing.append("position")
            if self.length is None:
                missing.append("length")
            if missing:
                raise ValueError(
                    f"连接元件「{label}」（{self.type}）必须给出 "
                    f"{'、'.join(missing)}（mm）；"
                    f"键起/止 = 中心 ∓ 长度/2 必须落在轴内")
        if self.type == "splined":
            missing = []
            if self.dBK <= 0:
                missing.append("dBK")
            if self.z <= 0:
                missing.append("z")
            if self.b <= 0:
                missing.append("b")
            if missing:
                raise ValueError(
                    f"花键连接「{label}」必须给出 {'、'.join(missing)}"
                    f"（小径 dBK>0、齿数 z>0、齿宽 b>0），当前 dBK={self.dBK:g}, "
                    f"z={self.z}, b={self.b:g}")
        if self.type == "interference" and self.position is None:
            raise ValueError(
                f"过盈配合「{label}」必须给出 position（mm），用于标注连接位置")
        return self


class NotchInput(FiniteInputModel):
    """缺口 / 应力集中参数（mm）"""
    model_config = ConfigDict(extra="forbid")
    key_type: KeyType = "平键"
    # P4b：连接元件列表。**给了就以它为准**（空列表 = 声明"没有连接" → 不产生连接类校核截面）；
    #      不给则按下面的旧字段归一化（旧工程文件行为不变）。
    connections: Optional[List[ConnectionInput]] = Field(
        default=None, max_length=MAX_CONNECTIONS,
        description="连接元件列表（SC-016：最多 %d 条）" % MAX_CONNECTIONS)
    # 退刀槽标准："-" = 不查表（r=0、t=step/2 → 无应力集中）；DIN509E / DIN509F = 查对应标准表。
    # 缺省取 DIN509E：改动前该字段**从未接线**（计算结果恒等于 DIN509E），
    # 所以缺省值定成 DIN509E 才能让"不传该字段"的老调用方行为逐位不变。
    # "-" 保留为**显式**的不查表语义（2026-10-01 用户拍板，见 tests/test_undercut_standard.py）。
    undercut_standard: Literal["-", "DIN509E", "DIN509F"] = "DIN509E"
    parallel_key_count: Literal["单键", "双键"] = "单键"
    parallel_key_pos: float = 0.0
    parallel_key_len: float = 0.0
    splined_key_pos: float = 0.0
    splined_key_len: float = 0.0
    splined_key_d: float = 0.0
    splined_key_z: float = 0.0
    splined_key_b: float = 0.0
    u_notch_pos: float = 0.0
    u_notch_t: float = 0.0
    u_notch_r: float = 0.0
    v_notch_pos: float = 0.0
    v_notch_t: float = 0.0
    rect_notch_pos: float = 0.0
    rect_notch_t: float = 0.0
    rect_notch_m: float = 0.0
    rect_notch_r: float = 0.0
    trans_hole_pos: float = 0.0
    trans_hole_r: float = 0.0


class StressTypesInput(FiniteInputModel):
    """应力类型与系数"""
    model_config = ConfigDict(extra="forbid")
    axial: StressType = "脉动"
    torsion: StressType = "脉动"
    bending: StressType = "交变"
    Kzd: float = Field(default=1.0, gt=0, description="拉压疲劳系数修正")
    Kt: float = Field(default=1.0, gt=0, description="扭转疲劳系数修正")
    Kb: float = Field(default=1.0, gt=0, description="弯曲疲劳系数修正")


class SpectrumBinInput(FiniteInputModel):
    """载荷谱的一个分箱（DIN 743-4）：一组载荷比例 + 循环数来源。

    载荷走**比例口径**（Q1 定案）：基准工况 = 1.0。扭矩比例作用在功率上，
    该箱扭矩 = k_torque × 基准扭矩；齿轮力随齿轮扭矩同步缩放。
    """
    label: str = Field(default="", description="工况类型（启动冲击/满载匀速/空载/制动…）")
    trigger: str = Field(default="", description="触发事件说明（每次启停/每次升降…）")
    k_torque: float = Field(default=1.0, ge=0, description="扭矩比例（基准工况 = 1.0）")
    k_force: float = Field(default=1.0, ge=0, description="外部径向力/弯矩比例")
    k_axial: float = Field(default=1.0, ge=0, description="外部轴向力比例")
    speed_rpm: Optional[float] = Field(default=None, gt=0, description="该箱转速；缺省用基准转速")
    time_share: Optional[float] = Field(default=None, ge=0, description="占设计寿命总运行时间的比例")
    event_share: Optional[float] = Field(default=None, ge=0, description="占设计寿命总事件数的比例")
    hours: Optional[float] = Field(default=None, ge=0, description="直接给该箱运行小时（优先于 time_share）")
    events: Optional[float] = Field(default=None, ge=0, description="直接给该箱扭转事件数（优先于 event_share）")
    cycles_bending: Optional[float] = Field(default=None, ge=0, description="直接给弯曲循环数（优先于自动换算）")
    cycles_torsion: Optional[float] = Field(default=None, ge=0, description="直接给扭转循环数（优先于自动换算）")


class SpectrumInput(FiniteInputModel):
    """DIN 743-4 载荷谱校核输入（可选块；enabled=false 时完全不参与计算）。"""
    enabled: bool = False
    bins: List[SpectrumBinInput] = Field(default_factory=list, max_length=MAX_SPECTRUM_BINS,
                                         description="分箱列表（建议 3~8 箱；SC-016：最多 %d 箱）" % MAX_SPECTRUM_BINS)
    total_hours: Optional[float] = Field(default=None, ge=0, description="设计寿命总运行小时（配合 time_share）")
    total_events: Optional[float] = Field(default=None, ge=0, description="设计寿命总事件数（配合 event_share）")
    z_cycles_per_rev: float = Field(default=1.0, gt=0, description="每转的弯曲循环数（旋转轴+固定方向外力 = 1）")
    q_sigma: float = Field(default=5.0, gt=0, description="弯曲 Wöhler 指数 qσ（缺省 5）")
    q_tau: float = Field(default=8.0, gt=0, description="扭转 Wöhler 指数 qτ（缺省 8）")
    N_D: float = Field(default=1.0e6, gt=0, description="耐久极限循环数 N_D")
    N_S: float = Field(default=1.0e3, gt=0, description="疲劳强度域下限 N_S（10³）")
    D_M: float = Field(default=0.3, gt=0, le=1.0, description="Miner 和极限修正系数（推荐 0.3）")
    D_M_alt: float = Field(default=1.0, gt=0, le=1.0, description="双档上限（文档建议 0.3 与 1.0 各算一遍）")
    S_min: float = Field(default=1.2, gt=0, description="最小安全系数（方法要求 ≥1.2）")
    use_all_bins: Optional[bool] = Field(default=None, description="None = 按 Σn_i ≥ N_D 自动判定分箱取舍")


class CalculateRequest(FiniteInputModel):
    """POST /api/calculate 请求体"""
    model_config = ConfigDict(extra="forbid")
    shaft: ShaftInput
    bearings: BearingsInput
    gears: List[GearInput] = Field(min_length=1, max_length=MAX_GEARS,
                                   description="齿轮载荷列表（建议① 列表模型；SC-016：最多 %d 个）" % MAX_GEARS)
    ext_loads: List[ExtLoadInput] = Field(default_factory=list, max_length=MAX_EXT_LOADS,
                                          description="外部载荷列表（SC-016：最多 %d 条）" % MAX_EXT_LOADS)
    notch: NotchInput = Field(default_factory=NotchInput)
    stress_types: StressTypesInput = Field(default_factory=StressTypesInput)
    legacy_params: Optional[Dict[str, Any]] = Field(
        default=None,
        description="旧版扁平参数字典（工程文件），结构化字段优先级更高")
    spectrum: Optional[SpectrumInput] = Field(
        default=None,
        description="DIN 743-4 载荷谱校核（可选；enabled=true 时才计算）")

    @model_validator(mode="before")
    @classmethod
    def _reject_non_finite_legacy(cls, data):
        """legacy_params 是自由字典 → Pydantic 不会递归管它，这里自己走一遍（SC-001）。

        拒绝：嵌套 list/dict 里的 NaN / ±Infinity，以及字符串形态 "NaN"/"Infinity"
        （Python 的 json.loads 默认接受 NaN/Infinity 字面量，所以这条路径是真实的洞）。
        """
        if isinstance(data, dict):
            lp = data.get("legacy_params")
            if lp is not None:
                hit = _first_non_finite(lp, "legacy_params")
                if hit:
                    raise ValueError(
                        f"legacy_params 含非有限数值：{hit[0]} = {hit[1]!r}"
                        f"（NaN / ±Infinity 不允许进入计算）")
        return data


class ErrorItem(BaseModel):
    field: Optional[str] = None
    code: str
    message: str


class ErrorResponse(BaseModel):
    ok: Literal[False] = False
    errors: List[ErrorItem]


Severity = Literal["INFO", "WARNING", "ERROR", "FATAL"]
CalcStatus = Literal["complete", "partial", "failed"]


class DiagnosticItem(BaseModel):
    """一条计算诊断（SC-005 / P0-05）。

    severity：INFO(口径说明) / WARNING(不降级但需注意) / ERROR(结果不完整) /
    FATAL(不可用)。stage：出问题的计算阶段（bearing_reaction / safety_factors /
    notch_setup / torque / spectrum …）。code：机器可读的稳定标识。
    """
    code: str
    severity: Severity
    stage: str
    message: str
    field: Optional[str] = None


class CalculateResponse(BaseModel):
    """计算响应。

    非有限浮点约定：JSON 无 Infinity/NaN，本服务统一在序列化阶段把
    inf / -inf / nan 写成字符串 "inf" / "-inf" / "nan"（见
    services.serialize.plain）。安全系数里的 inf 是有意义的正常值
    （该截面应力为零），必须与"未计算"的 null 区分。

    注意：不要把原始 float 直接交给本模型序列化 —— Pydantic v2 的
    ser_json_inf_nan 默认为 'null'，会把 inf 静默转成 null。

    计算完整性契约（SC-005）：
      · `ok=true`（且 `calculation_status="complete"`）**仅当所有必需计算阶段成功**；
      · 任一必需阶段失败/降级 → HTTP 仍 200（核心结果还在），但 `ok=false`、
        `calculation_status="partial"`，并在 `diagnostics` 里给出 severity=ERROR 的条目；
      · 前端**不得**把 partial 当正式结果展示：必须显示"结果不完整"横幅 + 诊断条目；
      · 输入非法 / 计算无法进行 → 400 / 422 / 500（此时不返回本模型）。
    """

    ok: bool = Field(default=True,
                     description="true ⟺ calculation_status == 'complete'（所有必需计算阶段成功）")
    calculation_status: CalcStatus = Field(default="complete",
        description="complete=完整结果；partial=部分结果（见 diagnostics）；failed=不可用")
    diagnostics: List[DiagnosticItem] = Field(default_factory=list,
        description="结构化计算诊断（阶段/等级/代码/信息）")
    results: Dict[str, Any] = Field(description="全部计算结果（反力/弯矩/扭矩/应力/材料/截面/安全系数…）")
    safety_factors: Dict[str, Any] = Field(default_factory=dict, description="7 类缺口疲劳安全系数")
    loads: Dict[str, Any] = Field(default_factory=dict, description="归一化后的载荷列表")
    diagrams: Dict[str, Any] = Field(default_factory=dict,
        description="图表数据：bending（N·m 弯矩曲线）/ deflection（μm 挠度曲线）/ stress（危险截面摘要）")
    warnings: List[str] = Field(default_factory=list, description="计算层告警（非致命）")
    spectrum: Dict[str, Any] = Field(default_factory=dict,
        description="DIN 743-4 载荷谱校核结果（分箱/逐截面 v·KK·等效幅·S·N_L/寿命指标）；未启用时为空")
    meta: Dict[str, Any] = Field(default_factory=dict)


class HealthResponse(BaseModel):
    ok: Literal[True] = True
    service: str
    version: str
    uptime_s: float
    pipeline: str


class MaterialItem(BaseModel):
    code: str
    sigma_B: float
    sigma_S: float
    sigma_zdW: float
    sigma_bW: float
    tau_tW: float
    # ---- SC-009：结构化材料元数据（标准/供货状态/热处理/来源/有效直径区间）----
    standard: str = ""
    delivery_state: str = ""
    heat_treatment: str = ""
    source: str = ""
    d_eff_min: float | None = None
    d_eff_max: float | None = None
    db_version: str = ""


class MaterialDbInfo(BaseModel):
    db_version: str
    count: int
    codes: List[str]
    standard_basis: str
    source_note: str
    d_eff_range_applied: bool
