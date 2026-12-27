# calculators/axial_force_calculator.py
from utils.notify import notify_error

from models.load_model import LoadType, get_gears, get_ext_loads


def _sum(values, default=0.0):
    """单个值直接返回、多个才求和（保证单载荷工况逐位一致）。"""
    if not values:
        return default
    if len(values) == 1:
        return values[0]
    return sum(values)


class AxialForceCalculator:
    def __init__(self):
        pass  # 不再接收 main_window

    def calculate_axial_forces(self, params):
        """
        根据参数计算轴承的附加轴向力和实际轴向力。
        所有参数均来自 params 字典。

        建议① P2：轴向力来源改为"载荷列表聚合" —— 多个齿轮的 Fa 逐项相加、
        多个外部轴向力逐项相加；单齿轮/单外载时与重构前逐位一致。
        """
        # 提取轴承参数（已由 MainWindow 填入）
        try:
            Fr_DE_bearing = params['Fr_DE_bearing']
            Fr_NDE_bearing = params['Fr_NDE_bearing']

            DE_bearing_group = params['DE_bearing_group']
            NDE_bearing_group = params['NDE_bearing_group']
            DE_bearing_mounting = params['DE_bearing_mounting']
            NDE_bearing_mounting = params['NDE_bearing_mounting']

            # 从 params 获取几何参数（MainWindow 已填入）
            DE_bearing_Y = params['DE_bearing_Y'] 
            NDE_bearing_Y = params['NDE_bearing_Y'] 
            DE_bearing_R = params['DE_bearing_R'] 
            NDE_bearing_R = params['NDE_bearing_R'] 

            # 轴向力：由载荷列表聚合（无列表时回退到旧键，行为不变）
            gears = get_gears(params)
            ext_loads = get_ext_loads(params)
            gear_force_axial = _sum(
                [g.force_axial for g in gears] if gears else [],
                default=params.get('gear_force_axial', 0.0),
            )
            Ext_force_axial = _sum(
                [l.magnitude for l in ext_loads if l.load_type is LoadType.AXIAL],
                default=params.get('Ext_force_axial', 0.0),
            )
            DE_bearing_mountingstyle = params['DE_bearing_mountingstyle']
            NDE_bearing_mountingstyle = params['NDE_bearing_mountingstyle']

            # 计算附加轴向力 (Fs)
            Fs_DE_bearing = 0.0
            Fs_NDE_bearing = 0.0

            # 圆锥滚子轴承
            if DE_bearing_group == '圆锥滚子轴承':
                if DE_bearing_mounting == '正装':
                    Fs_DE_bearing = abs(Fr_DE_bearing) / (2 * DE_bearing_Y)
                else:  # 反装
                    Fs_DE_bearing = -abs(Fr_DE_bearing) / (2 * DE_bearing_Y)

            if NDE_bearing_group == '圆锥滚子轴承':
                if NDE_bearing_mounting == '正装':
                    Fs_NDE_bearing = -abs(Fr_NDE_bearing) / (2 * NDE_bearing_Y)
                else:  # 反装
                    Fs_NDE_bearing = abs(Fr_NDE_bearing) / (2 * NDE_bearing_Y)

            # 角接触球轴承
            if DE_bearing_group == '角接触球轴承':
                if DE_bearing_mounting == '正装':
                    Fs_DE_bearing = abs(Fr_DE_bearing) * DE_bearing_R
                else:  # 反装
                    Fs_DE_bearing = -abs(Fr_DE_bearing) * DE_bearing_R

            if NDE_bearing_group == '角接触球轴承':
                if NDE_bearing_mounting == '正装':
                    Fs_NDE_bearing = -abs(Fr_NDE_bearing) * NDE_bearing_R
                else:  # 反装
                    Fs_NDE_bearing = abs(Fr_NDE_bearing) * NDE_bearing_R

            # 非指定类型，Fs = 0
            if DE_bearing_group not in ['圆锥滚子轴承', '角接触球轴承']:
                Fs_DE_bearing = 0.0
            if NDE_bearing_group not in ['圆锥滚子轴承', '角接触球轴承']:
                Fs_NDE_bearing = 0.0

            # 计算实际轴向力 (Fa)
            Fa_DE_bearing = 0.0
            Fa_NDE_bearing = 0.0

            # Case 1: 两侧均为单侧固定
            # 符号口径：Fa_DE = +方向（DE 轴承只能往 + 推）、Fa_NDE = −方向（NDE 只能往 − 推），
            # 故平衡式 Fa_DE + Fa_NDE + ΣFa = 0（见 services/equilibrium.py EQUILIBRIUM_AXIAL）。
            # 2026-12-27：else 分支原来写成 +|Fs_DE + ΣFa| —— 丢了 NDE 的负号，与 if 分支
            # （Fa_NDE = Fs_NDE < 0）自相矛盾，轴向力平衡诊断（门 42）在「DE 侧径向力很大 /
            # 齿轮在支点外」的工况上会直接报错。改为取负号。金标 6 工况全走 if 分支 → 数值不变。
            if DE_bearing_mountingstyle == '单侧固定' and NDE_bearing_mountingstyle == '单侧固定':
                Fa_total = abs(Fs_NDE_bearing + gear_force_axial + Ext_force_axial)
                if Fa_total > Fs_DE_bearing:
                    Fa_DE_bearing = abs(Fs_NDE_bearing + gear_force_axial + Ext_force_axial)
                    Fa_NDE_bearing = Fs_NDE_bearing
                else:
                    Fa_DE_bearing = Fs_DE_bearing
                    Fa_NDE_bearing = -abs(Fs_DE_bearing + gear_force_axial + Ext_force_axial)

            # Case 2: 一侧双侧固定，另一侧浮动
            elif (DE_bearing_mountingstyle == '双侧固定' and NDE_bearing_mountingstyle == '浮动') or \
                 (DE_bearing_mountingstyle == '浮动' and NDE_bearing_mountingstyle == '双侧固定'):
                if DE_bearing_mountingstyle == '双侧固定':
                    Fa_DE_bearing = gear_force_axial + Ext_force_axial
                    Fa_NDE_bearing = 0.0
                else:  # NDE 固定
                    Fa_DE_bearing = 0.0
                    Fa_NDE_bearing = gear_force_axial + Ext_force_axial
            else:
                # 默认情况
                Fa_DE_bearing = 0.0
                Fa_NDE_bearing = 0.0

            return {
                'Fs_DE_bearing': Fs_DE_bearing,
                'Fs_NDE_bearing': Fs_NDE_bearing,
                'Fa_DE_bearing': Fa_DE_bearing,
                'Fa_NDE_bearing': Fa_NDE_bearing,
            }

        except Exception as e:
            notify_error("轴向力计算错误", f"轴向力计算失败: {str(e)}")
            return {
                'Fs_DE_bearing': 0.0,
                'Fs_NDE_bearing': 0.0,
                'Fa_DE_bearing': 0.0,
                'Fa_NDE_bearing': 0.0,
            }
