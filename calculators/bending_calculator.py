# calculators/bending_calculator.py
import math
from utils.notify import notify_error

from models.load_model import LoadType, get_gears, get_ext_loads


def _total(values, default=0.0):
    """聚合助手（建议① P2）。

    单个值直接返回、多个才求和 —— 这样单载荷工况下与旧实现**逐位一致**
    （避免 `0.0 + x` 在 x = -0.0 时翻转符号、也避免多余的一次浮点加法）。
    """
    if not values:
        return default
    if len(values) == 1:
        return values[0]
    return sum(values)


def calculate_forces_and_moments(params):
    """
    支反力计算函数（按载荷来源分解）
    适用于被驱动齿轮（输出轴）
    返回总支反力及分解结果

    建议① P2：载荷来源改为遍历载荷列表（齿轮列表 + 外部载荷列表），
    单齿轮/单外载时与重构前逐位一致；累加顺序固定为
    齿轮径向 → 齿轮轴向弯矩 → 齿轮切向 → 外部径向力 → 外部弯矩。
    """
    try:
        # 提取参数
        Load_power = params['Load_power']
        Load_rev = params['Load_rev']
        Load_direction = params['Load_direction']
        gear_alpha_n = params['gear_alpha_n']
        gear_beta_n = params['gear_beta_n']
        gear_direction = params['gear_direction']
        o_DE_bearing_force = params['o_DE_bearing_force']
        o_NDE_bearing_force = params['o_NDE_bearing_force']

        gears = get_gears(params)
        ext_loads = get_ext_loads(params)
        if not gears:
            raise ValueError("未提供齿轮载荷")

        # 轴承位置
        x_A = min(o_DE_bearing_force, o_NDE_bearing_force)
        x_B = max(o_DE_bearing_force, o_NDE_bearing_force)
        L = x_B - x_A
        if L <= 0:
            raise ValueError("轴承间距必须为正")

        # 辅助函数：点载荷支反力（**严格静力**，含外伸段）
        #   对 A 支点取矩：R_B·L = F·(x_f − x_A)（带符号力臂），R_A = F − R_B。
        #   跨内 x_A ≤ x_f ≤ x_B 时与旧实现逐位相同（a = x_f − x_A）；
        #   外伸段（x_f < x_A 或 x_f > x_B）旧实现把力臂镜像进跨内（R_B = F·a/L，
        #   即把载荷当作放在跨内距 A 为 a 处），与静力不符：符号错、远端支反力差
        #   F·a/L 的 2 倍。现统一用带符号力臂（2026-12-27 用户裁定：严格静力）。
        def calc_point_load_reactions(F, x_f, x_A, x_B):
            L_beam = x_B - x_A
            if x_A <= x_f <= x_B:
                a = x_f - x_A
                R_B = F * a / L_beam
                R_A = F - R_B
            else:
                R_B = F * (x_f - x_A) / L_beam
                R_A = F - R_B
            return R_A, R_B

        # 辅助函数：弯矩载荷支反力
        def calc_moment_reactions(M, x_A, x_B):
            L_beam = x_B - x_A
            R = M / L_beam
            return -R, R

        # 初始化支反力
        gear_R_A_xy = gear_R_B_xy = gear_R_A_xz = gear_R_B_xz = 0.0
        ext_radial_R_A_xy = ext_radial_R_B_xy = 0.0
        ext_moment_R_A_xy = ext_moment_R_B_xy = 0.0

        # 1. 齿轮力（逐个齿轮；单齿轮时累加次序与旧实现相同）
        gear_force_axial_list = []
        gear_force_t_list = []
        gear_force_radial_list = []
        M_gear_moment_list = []
        # P4a：多齿轮时记录**每个齿轮自己**的支反力（供弯矩逐载荷叠加）；单齿轮不产生新键
        gear_per_load_raw = []

        gear_alpha_t = math.atan(math.tan(math.radians(gear_alpha_n)) / math.cos(math.radians(gear_beta_n)))

        for gear in gears:
            gear_dm = gear.dm
            o_gear_force = gear.o_gear_force
            gear_beta_n_i = gear.beta_n

            # 计算齿轮切向力
            gear_force_t = params.get('gear_force_t', 0.0) if len(gears) == 1 \
                else gear.legacy_force_tangential
            if gear_force_t == 0.0:
                if gear_dm <= 0:
                    raise ValueError("齿轮分度圆直径必须为正数")
                gear_force_t_magnitude = Load_power * 1000 * 30 / (math.pi * Load_rev * (0.5 * gear_dm / 1000))
                if Load_direction == "顺时针":
                    gear_force_t = -gear_force_t_magnitude
                else:
                    gear_force_t = gear_force_t_magnitude

            # 计算轴向力
            gear_force_axial = params.get('gear_force_axial', 0.0) if len(gears) == 1 \
                else gear.legacy_force_axial
            if gear_force_axial == 0.0:
                gear_force_axial_magnitude = abs(gear_force_t) * math.tan(math.radians(gear_beta_n_i))
                if gear_direction == "右旋":
                    gear_force_axial = -gear_force_axial_magnitude if Load_direction == "顺时针" else gear_force_axial_magnitude
                else:
                    gear_force_axial = gear_force_axial_magnitude if Load_direction == "顺时针" else -gear_force_axial_magnitude

            # 计算径向力
            gear_force_radial = abs(gear_force_t) * math.tan(gear_alpha_t)

            # 回填到载荷对象（建议①：载荷对象自带派生力）
            gear.force_tangential = gear_force_t
            gear.force_axial = gear_force_axial
            gear.force_radial = gear_force_radial
            gear.legacy_force_tangential = gear_force_t
            gear.legacy_force_axial = gear_force_axial

            if abs(gear_force_radial) > 1e-6:
                R_A, R_B = calc_point_load_reactions(gear_force_radial, o_gear_force, x_A, x_B)
                gear_R_A_xy += R_A
                gear_R_B_xy += R_B
                g_R_A_xy, g_R_B_xy = R_A, R_B
            else:
                g_R_A_xy = g_R_B_xy = 0.0
            M_gear_moment = gear_force_axial * (gear_dm / 2.0)
            if abs(M_gear_moment) > 1e-6:
                R_A, R_B = calc_moment_reactions(M_gear_moment, x_A, x_B)
                gear_R_A_xy += R_A
                gear_R_B_xy += R_B
                g_R_A_xy += R_A
                g_R_B_xy += R_B
            if abs(gear_force_t) > 1e-6:
                R_A, R_B = calc_point_load_reactions(gear_force_t, o_gear_force, x_A, x_B)
                gear_R_A_xz += R_A
                gear_R_B_xz += R_B
                g_R_A_xz, g_R_B_xz = R_A, R_B
            else:
                g_R_A_xz = g_R_B_xz = 0.0

            if len(gears) > 1:
                gear_per_load_raw.append({
                    'position': o_gear_force,
                    'name': getattr(gear, 'name', '') or f"齿轮{len(gear_per_load_raw) + 1}",
                    'R_A_xy': g_R_A_xy, 'R_B_xy': g_R_B_xy,
                    'R_A_xz': g_R_A_xz, 'R_B_xz': g_R_B_xz,
                    'force_radial': gear_force_radial,
                    'force_tangential': gear_force_t,
                    'force_axial': gear_force_axial,
                    'M_gear_moment': M_gear_moment,
                })

            gear_force_axial_list.append(gear_force_axial)
            gear_force_t_list.append(gear_force_t)
            gear_force_radial_list.append(gear_force_radial)
            M_gear_moment_list.append(M_gear_moment)

        # 2. 外部径向力（可多条）
        for load in ext_loads:
            if load.load_type is not LoadType.RADIAL:
                continue
            if abs(load.magnitude) > 1e-6:
                R_A, R_B = calc_point_load_reactions(load.magnitude, load.position, x_A, x_B)
                ext_radial_R_A_xy += R_A
                ext_radial_R_B_xy += R_B

        # 3. 外部弯矩（可多条；输入单位 N·m，内部转 N·mm）
        for load in ext_loads:
            if load.load_type is not LoadType.MOMENT:
                continue
            ext_bending = load.magnitude * 1000
            if abs(ext_bending) > 1e-6:
                R_A, R_B = calc_moment_reactions(ext_bending, x_A, x_B)
                ext_moment_R_A_xy += R_A
                ext_moment_R_B_xy += R_B

        # 映射到 DE/NDE
        def map_to_bearings(R_A, R_B, x_A_pos, x_B_pos, o_DE, o_NDE):
            if x_A_pos == o_DE:
                return -R_A, -R_B
            else:
                return -R_B, -R_A

        Fr_xy_DE_gear, Fr_xy_NDE_gear = map_to_bearings(gear_R_A_xy, gear_R_B_xy, x_A, x_B, o_DE_bearing_force, o_NDE_bearing_force)
        Fr_xz_DE_gear, Fr_xz_NDE_gear = map_to_bearings(gear_R_A_xz, gear_R_B_xz, x_A, x_B, o_DE_bearing_force, o_NDE_bearing_force)
        Fr_xy_DE_ext_radial, Fr_xy_NDE_ext_radial = map_to_bearings(ext_radial_R_A_xy, ext_radial_R_B_xy, x_A, x_B, o_DE_bearing_force, o_NDE_bearing_force)
        Fr_xy_DE_ext_moment, Fr_xy_NDE_ext_moment = map_to_bearings(ext_moment_R_A_xy, ext_moment_R_B_xy, x_A, x_B, o_DE_bearing_force, o_NDE_bearing_force)

        # P4a：每个齿轮自己的支反力（映射到 DE/NDE）；只有多齿轮才产出该键
        gear_per_load = []
        for g in gear_per_load_raw:
            d_xy, n_xy = map_to_bearings(g['R_A_xy'], g['R_B_xy'], x_A, x_B,
                                         o_DE_bearing_force, o_NDE_bearing_force)
            d_xz, n_xz = map_to_bearings(g['R_A_xz'], g['R_B_xz'], x_A, x_B,
                                         o_DE_bearing_force, o_NDE_bearing_force)
            gear_per_load.append({
                'position': g['position'], 'name': g['name'],
                'Fr_xy_DE': d_xy, 'Fr_xy_NDE': n_xy,
                'Fr_xz_DE': d_xz, 'Fr_xz_NDE': n_xz,
                'force_radial': g['force_radial'], 'force_tangential': g['force_tangential'],
                'force_axial': g['force_axial'], 'M_gear_moment': g['M_gear_moment'],
            })

        # 总支反力
        Fr_xy_DE_total = Fr_xy_DE_gear + Fr_xy_DE_ext_radial + Fr_xy_DE_ext_moment
        Fr_xy_NDE_total = Fr_xy_NDE_gear + Fr_xy_NDE_ext_radial + Fr_xy_NDE_ext_moment
        Fr_xz_DE_total = Fr_xz_DE_gear
        Fr_xz_NDE_total = Fr_xz_NDE_gear

        # 兼容字段：主齿轮（列表首个）的力与力矩
        result = {
            'Fr_xy_DE_total': Fr_xy_DE_total,
            'Fr_xy_NDE_total': Fr_xy_NDE_total,
            'Fr_xz_DE_total': Fr_xz_DE_total,
            'Fr_xz_NDE_total': Fr_xz_NDE_total,
            'Fr_xy_DE_bearing': Fr_xy_DE_gear,
            'Fr_xy_NDE_bearing': Fr_xy_NDE_gear,
            'Fr_xz_DE_bearing': Fr_xz_DE_gear,
            'Fr_xz_NDE_bearing': Fr_xz_NDE_gear,
            'FR_extFr_xy_DE_bearing': Fr_xy_DE_ext_radial,
            'FR_extFr_xy_NDE_bearing': Fr_xy_NDE_ext_radial,
            'B_extFr_DE_bearing': Fr_xy_DE_ext_moment,
            'B_extFr_NDE_bearing': Fr_xy_NDE_ext_moment,
            'gear_force_axial': _total(gear_force_axial_list),
            'gear_force_t': _total(gear_force_t_list),
            'gear_force_radial': _total(gear_force_radial_list),
            'M_gear_moment': _total(M_gear_moment_list),
            'Fr_DE_bearing': math.sqrt(Fr_xy_DE_total**2 + Fr_xz_DE_total**2),
            'Fr_NDE_bearing': math.sqrt(Fr_xy_NDE_total**2 + Fr_xz_NDE_total**2),
        }
        # 多齿轮才挂"每齿轮一份反力"（单齿轮不加键 → 桌面/金标逐位不变）
        if gear_per_load:
            result['gear_per_load'] = gear_per_load
        return result

    except Exception as e:
        notify_error("计算错误", f"支反力计算失败: {str(e)}")
        return {k: 0.0 for k in [
            'Fr_xy_DE_bearing', 'Fr_xy_NDE_bearing', 'Fr_xz_DE_bearing', 'Fr_xz_NDE_bearing',
            'Fr_xy_DE_total', 'Fr_xy_NDE_total', 'Fr_xz_DE_total', 'Fr_xz_NDE_total',
            'Fr_DE_bearing', 'Fr_NDE_bearing', 'gear_force_axial', 'gear_force_t', 'gear_force_radial'
        ]}
