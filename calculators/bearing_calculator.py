# calculators/bearing_calculator.py
from utils.notify import notify_error


def bearing_pressure_center_a(params, side):
    """轴承压力中心距 a (mm) 的**单一来源**（SC-006 / P1-01）。

    · 圆锥滚子轴承 → `{side}_bearing_a`
    · 角接触球轴承 → `{side}_bearing_a_ball`（缺失时回退 `a`，兼容旧参数文件）

    改动前：角接触球轴承也读了圆锥滚子的 `a` —— `a_ball` 只有输入/回显，从未接线
    （后端 service 照样把 `{side}_bearing_a_ball` 写进 params，但计算不用它）。
    """
    group = params.get(f"{side}_bearing_group")
    if group == "角接触球轴承":
        v = params.get(f"{side}_bearing_a_ball")
        if v is not None:
            return float(v)
    return float(params.get(f"{side}_bearing_a", 0.0) or 0.0)


def bearing_fulcrum_offset(params, side):
    """计算支点相对轴承**中心**的偏移 (mm)：(a − T/2) 按安装方式带符号（SC-006）。

    正装：DE 支点向 +x 偏、NDE 向 −x 偏（两支点互相靠近）；
    反装：方向相反（两支点互相远离）。非圆锥滚子/角接触球轴承 → 偏移 0。
    """
    group = params.get(f"{side}_bearing_group")
    mounting = params.get(f"{side}_bearing_mounting")
    if group not in ("圆锥滚子轴承", "角接触球轴承"):
        return 0.0
    d = bearing_pressure_center_a(params, side) - float(params.get(f"{side}_bearing_T", 0.0) or 0.0) * 0.5
    if mounting == "正装":
        return d if side == "DE" else -d
    if mounting == "反装":
        return -d if side == "DE" else d
    return 0.0


class BearingCalculator:
    def __init__(self):
        pass  # 不再依赖 MainWindow

    def calculate_bearing_force_positions(self, params):
        """计算轴承受力点坐标（完全从 params 取参）。

        支点 = 轴承中心 + `bearing_fulcrum_offset()`（单一来源：压力中心距与安装方式）。
        逐位等价于改动前的内联公式（圆锥滚子轴承）；角接触球轴承改用 `a_ball`（见上）。
        """
        positions = {}
        try:
            positions["o_DE_bearing_force"] = (
                params["o_DE_bearing_mid"] + bearing_fulcrum_offset(params, "DE"))
            positions["o_NDE_bearing_force"] = (
                params["o_NDE_bearing_mid"] + bearing_fulcrum_offset(params, "NDE"))
            return positions
        except Exception as e:
            notify_error("轴承计算错误", f"轴承受力点计算失败: {str(e)}")
            return {
                'o_DE_bearing_force': params.get('o_DE_bearing_mid', 0.0),
                'o_NDE_bearing_force': params.get('o_NDE_bearing_mid', 100.0)
            }

    def calculate_bearing_mid_positions(self, params):
        """计算轴承中点坐标（直接使用用户输入的轴承装配位置）"""
        return {
            'o_DE_bearing_mid': float(params['DE_bearing_pos']),
            'o_NDE_bearing_mid': float(params['NDE_bearing_pos'])
        }
