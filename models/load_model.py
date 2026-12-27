# models/load_model.py
"""
载荷领域模型 + 旧参数兼容层（建议① P1）

设计原则（见《建议1_载荷对象列表重构设计》§1）:
  1. 一处建模，处处受益：多齿轮、多外载、多键扭矩都由列表自然支持；
  2. 向后兼容：旧版单齿轮/单外载参数文件无损读取，重构前后结果逐位一致；
  3. 本模块只描述"载荷是什么"，不做力学计算（力学仍在 calculators/）。

P1 阶段本模块**不改变任何现有行为**：
  - `normalize_loads(params)` 只往 params 里"增加" `gears` / `ext_loads` 两个键，
    绝不覆盖、删除或改写任何旧字段，因此下游计算结果逐位不变；
  - 旧字段 (`gear_z / gear_mn / ...`, `Ext_force_radial / ...`) 全部原样保留，
    供仍按旧接口读取的模块（疲劳、轴图、结果表等）继续使用。

注意（口径差异，勿混淆）：
  - **2026-10-01 起：`gear_pos` 就是齿轮中点**，`o_gear_force = gear_pos`（合力点 = 中点），
    齿轮体 = [gear_pos − b/2, gear_pos + b/2]。旧口径曾把 `gear_pos` 当齿轮右端面、
    并令 `o_gear_force = gear_pos − 0.5*gear_b`，两处口径并存导致扭矩带/轴图各偏 b/2。
  - `o_Ext_force_axial` 取的是 `Ext_force_axial` 的**数值**而非位置，因此本模块按
    "位置字段缺失"如实建模为 position=None。
"""

from dataclasses import dataclass, field
from enum import Enum
from typing import List, Optional


class LoadType(Enum):
    """载荷类型。"""
    GEAR = "gear"        # 齿轮力（由齿轮参数自动推导 Fr/Fa/Ft）
    RADIAL = "radial"    # 外部径向力（联轴器/带轮/链轮不平衡力等）
    AXIAL = "axial"      # 外部轴向力
    MOMENT = "moment"    # 外部弯矩


class Direction(Enum):
    """载荷方向（沿用现有离散枚举，任意空间角度在后续建议中扩展）。"""
    UP = "up"
    DOWN = "down"
    LEFT = "left"
    RIGHT = "right"
    FORWARD = "forward"
    BACKWARD = "backward"


@dataclass
class BaseLoad:
    """载荷基类：一个作用点 + 一个方向。"""
    load_type: LoadType = LoadType.RADIAL
    position: Optional[float] = None      # 作用点 x 坐标 (mm)
    direction: Direction = Direction.DOWN
    name: str = ""


@dataclass
class GearLoad(BaseLoad):
    """齿轮载荷：由齿数/模数/螺旋角/齿宽推导 Fr/Fa/Ft 与合力点。

    字段说明见《建议1》§3。派生字段（dm / o_gear_force / force_*）由
    ForceCalculator 在 P2 阶段填充；P1 阶段仅作为数据容器存在。
    """
    load_type: LoadType = LoadType.GEAR
    z: int = 0                  # 齿数
    mn: float = 0.0             # 法向模数
    beta_n: float = 0.0         # 螺旋角 (deg)
    b: float = 0.0              # 齿宽
    power: float = 0.0          # 该齿轮输出的功率 (kW)，扭矩分配依据（供建议②）
    role: str = "自动"          # 扭矩角色（P4d）：自动 / 输入 / 输出
    # ---- 派生字段（由 ForceCalculator 填充）----
    dm: float = 0.0             # gear_dm = z·mn/cos(βn)
    o_gear_force: float = 0.0   # 合力点 = position（齿轮中点；齿轮体 = position ∓ b/2）
    force_radial: float = 0.0
    force_axial: float = 0.0
    force_tangential: float = 0.0
    # 兼容：旧代码用 gear_force_axial / gear_force_t 两个键，暂随对象携带
    legacy_force_axial: float = 0.0
    legacy_force_tangential: float = 0.0


@dataclass
class PointLoad(BaseLoad):
    """点载荷：外部径向力/轴向力/弯矩。"""
    magnitude: float = 0.0      # N（力）或 N·mm（弯矩）


# --------------------------------------------------------------------------
# 连接元件（P4b）：与"载荷元件"按**目的**分家
# --------------------------------------------------------------------------
# 载荷元件（上面的 gears / ext_loads）描述轴上**受力情况** → 产出弯矩/扭矩/轴向力图；
# 连接元件描述元件与轴的**连接形式** → 产出缺口形式与应力集中 → 校核截面清单。
# 两者互不依赖，只在疲劳校核那一步汇合。两条纪律（护栏化）：
#   1) 连接元件不许碰力学：加/改连接不得改变任何弯矩/扭矩/轴向力数值；
#   2) 载荷元件不许碰缺口：加一个齿轮不得凭空产生/消失校核截面。
class ConnectionType(Enum):
    """元件与轴的连接形式。"""
    NONE = "none"                 # 未声明 / 光轴（不产生任何连接引起的缺口）
    PARALLEL_KEY = "parallel_key" # 平键
    SPLINED_KEY = "splined"       # 花键
    INTERFERENCE = "interference" # 过盈配合（本轮只登记，不计算 —— Kt 需标准原文）


@dataclass
class ConnectionElement:
    """一条连接（目的：提供 notch → 校核截面）。**不含任何力/载荷字段。**

    - `position` 是连接中心（用户填的元件座中心，如齿轮中点）；
    - `length` 是键/花键的轴向长度；键起/止 = position ∓ length/2；
    - `attached_to` 只是**关联展示**（如 "齿轮1"），不参与计算 —— 位置一律以用户填的为准，
      **绝不因为某个齿轮存在就自动假设它带平键**。
    """
    conn_type: ConnectionType = ConnectionType.NONE
    position: Optional[float] = None
    length: Optional[float] = None
    name: str = ""
    attached_to: str = ""
    # 花键专用（沿用既有参数名）
    dBK: float = 0.0
    z: int = 0
    b: float = 0.0
    role: str = "自动"          # 扭矩角色（P4d）：自动 / 输入 / 输出

    @property
    def start(self) -> Optional[float]:
        if self.position is None or not self.length:
            return None
        return self.position - self.length / 2.0

    @property
    def end(self) -> Optional[float]:
        if self.position is None or not self.length:
            return None
        return self.position + self.length / 2.0


_CONNECTION_BY_NAME = {t.value: t for t in ConnectionType}


def connection_type_of(value) -> ConnectionType:
    """把字符串/枚举统一成 ConnectionType（未知 → NONE）。"""
    if isinstance(value, ConnectionType):
        return value
    if isinstance(value, str):
        return _CONNECTION_BY_NAME.get(value.strip().lower(), ConnectionType.NONE)
    return ConnectionType.NONE


def connections_from_legacy(params: dict) -> List[ConnectionElement]:
    """旧版"全局一把键"→ 一条连接元件（**无关联**：它不一定在任何元件座下）。

    S1 的那把键在 140 mm（DE 侧外伸段），并不在齿轮座下 —— 所以这里绝不替它
    认领某个齿轮（那会把校核截面放到错的地方）。
    """
    key_type = params.get("key_type", "平键")
    if key_type == "花键":
        pos = _as_float(params.get("splined_key_pos"))
        length = _as_float(params.get("splined_key_len"))
        dBK = _as_float(params.get("splined_key_d"))
        z = int(_as_float(params.get("splined_key_z")))
        b = _as_float(params.get("splined_key_b"))
        if pos > 0 and length > 0 and dBK > 0 and z > 0 and b > 0:
            return [ConnectionElement(
                conn_type=ConnectionType.SPLINED_KEY, position=pos, length=length,
                name="花键1", dBK=dBK, z=z, b=b)]
        return []
    pos = _as_float(params.get("parallel_key_pos"))
    length = _as_float(params.get("parallel_key_len"))
    if pos > 0 and length > 0:
        return [ConnectionElement(
            conn_type=ConnectionType.PARALLEL_KEY, position=pos, length=length, name="键1")]
    return []


def get_connections(params: dict) -> List[ConnectionElement]:
    """取连接元件列表。

    - `params['connections']` **存在**（含空列表）→ 以它为准：空列表 = 用户声明"没有连接"，
      于是**不产生任何连接类校核截面**（不许退回默认平键）；
    - 不存在 → 按旧字段归一化（旧的单键工程文件行为不变）。
    """
    conns = params.get("connections")
    if conns is None:
        return connections_from_legacy(params)
    out = []
    for c in conns:
        if isinstance(c, ConnectionElement):
            out.append(c)
        elif isinstance(c, dict):
            out.append(ConnectionElement(
                conn_type=connection_type_of(c.get("conn_type") or c.get("type")),
                position=c.get("position"),
                length=c.get("length"),
                name=c.get("name") or "",
                attached_to=c.get("attached_to") or "",
                dBK=_as_float(c.get("dBK") or c.get("splined_key_d")),
                z=int(_as_float(c.get("z") or c.get("splined_key_z"))),
                b=_as_float(c.get("b") or c.get("splined_key_b")),
                role=(c.get("role") or "自动"),
            ))
    return out


# --------------------------------------------------------------------------
# 兼容层
# --------------------------------------------------------------------------
# 旧版外部载荷字段 → (LoadType, 大小键, 位置键)
_LEGACY_EXT_LOAD_SPECS = (
    (LoadType.RADIAL, "Ext_force_radial", "Ext_force_radial_pos"),
    (LoadType.AXIAL, "Ext_force_axial", None),          # 旧版无位置输入框
    (LoadType.MOMENT, "Ext_bending", "Ext_bending_pos"),
)

# 外部载荷的默认名 —— **单一来源**：桌面归一化层与 Web 后端都从这里取，
# 免得同一载荷在两边叫不同名字（W2 金标回归抓到过 API 叫 F_moment、
# 桌面叫 M_bending 的不一致）。
EXT_LOAD_DEFAULT_NAMES = {
    LoadType.RADIAL: "F_radial",
    LoadType.AXIAL: "F_axial",
    LoadType.MOMENT: "M_bending",
    LoadType.GEAR: "齿轮1",
}


def default_ext_load_name(load_type) -> str:
    """外部载荷缺省名（请求未给 name 时用）。"""
    return EXT_LOAD_DEFAULT_NAMES.get(load_type, f"F_{load_type}")


def _as_float(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def normalize_loads(params: dict) -> dict:
    """旧版单载荷字段 → 载荷列表；已含列表时原样通过（幂等）。

    只**增加** `gears` / `ext_loads` 两个键，绝不改动任何旧字段，
    因此对现有计算链路是零行为影响（P1 验收：结果逐位一致）。
    """
    if "gears" not in params:
        gears: List[GearLoad] = []
        if params.get("gear_z"):
            gears.append(GearLoad(
                load_type=LoadType.GEAR,
                position=_as_float(params.get("gear_pos")),
                z=int(_as_float(params.get("gear_z"))),
                mn=_as_float(params.get("gear_mn")),
                beta_n=_as_float(params.get("gear_beta_n")),
                b=_as_float(params.get("gear_b")),
                power=_as_float(params.get("Load_power")),
                name="齿轮1",
                direction=Direction.DOWN,
            ))
        params["gears"] = gears

    if "ext_loads" not in params:
        ext: List[PointLoad] = []
        for load_type, magnitude_key, position_key in _LEGACY_EXT_LOAD_SPECS:
            magnitude = _as_float(params.get(magnitude_key))
            if magnitude != 0.0:
                ext.append(PointLoad(
                    load_type=load_type,
                    position=_as_float(params.get(position_key)) if position_key else None,
                    magnitude=magnitude,
                    name=default_ext_load_name(load_type),
                ))
        params["ext_loads"] = ext

    return params


def get_gears(params: dict) -> List[GearLoad]:
    """取齿轮载荷列表（缺省时按旧字段即时归一化，不落键）。"""
    gears = params.get("gears")
    if gears is None:
        return [g for g in normalize_loads(dict(params)).get("gears", [])] if params.get("gear_z") else []
    return gears


def get_ext_loads(params: dict) -> List[PointLoad]:
    """取外部载荷列表（缺省时按旧字段即时归一化，不落键）。"""
    ext = params.get("ext_loads")
    if ext is None:
        return list(normalize_loads(dict(params)).get("ext_loads", []))
    return ext
