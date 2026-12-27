# calculators/bending_moments.py
"""
弯矩纯算法（不含任何 GUI / 绘图依赖）

- calculate_bending_moments(params): 关键点弯矩值
- compute_bending_curves(params):    密集曲线数组
"""
import numpy as np


import logging  # SC-014（2026-12-27）：统一 logging，原 print 输出降为 DEBUG 级

log = logging.getLogger("shaftcalc.bending_moments")

def calculate_bending_moments(params):
    """
    根据用户提供的精确公式计算五个弯矩在关键点的值
    """
    # 提取参数
    Fr_xy_DE = params['Fr_xy_DE_bearing']
    Fr_xy_NDE = params['Fr_xy_NDE_bearing']
    Fr_xz_DE = params['Fr_xz_DE_bearing']
    Fr_xz_NDE = params['Fr_xz_NDE_bearing']
    Ext_force_radial = params['Ext_force_radial']
    Ext_bending = params['Ext_bending']
    Ext_force_axial = params.get('Ext_force_axial', 0.0)
    FR_extFr_xy_DE = params.get('FR_extFr_xy_DE_bearing', 0.0)
    FR_extFr_xy_NDE = params.get('FR_extFr_xy_NDE_bearing', 0.0)
    o_DE_bearing_mid = params['o_DE_bearing_mid']
    o_DE_bearing_force = params['o_DE_bearing_force']
    o_NDE_bearing_mid = params['o_NDE_bearing_mid']
    o_NDE_bearing_force = params['o_NDE_bearing_force']
    o_gear_force = params['o_gear_force']
    o_Ext_force_radial = params['o_Ext_force_radial']
    o_Ext_bending = params['o_Ext_bending']
    gear_force_radial = params.get('gear_force_radial', 0.0)
    gear_force_t = params.get('gear_force_t', 0.0)
    o_start = 0.0
    o_end = total_length = params['total_length']
    # 判断齿轮位置
    if o_gear_force > o_DE_bearing_force and o_gear_force < o_NDE_bearing_force:
        gear_position = 'between'
    else:
        gear_position = 'beyond_NDE'
    # 根据齿轮位置计算轴承支反力产生的弯矩
    if gear_position == 'between':
        # 齿轮在两个轴承之间
        Mxy_gear1 = Fr_xy_DE * (o_gear_force - o_DE_bearing_force) / 1000.0
        Mxy_gear2 = Fr_xy_NDE * (o_NDE_bearing_force - o_gear_force) / 1000.0
        Mxz_gear1 = Fr_xz_DE * (o_gear_force - o_DE_bearing_force) / 1000.0
        Mxz_gear2 = Fr_xz_NDE * (o_NDE_bearing_force - o_gear_force) / 1000.0
        # XY 平面
        Mxy_DE_mid = Fr_xy_DE * (o_DE_bearing_mid - o_DE_bearing_force) / 1000.0
        Mxy_DE_force = 0.0
        Mxy_NDE_force = 0.0
        Mxy_NDE_mid = Fr_xy_NDE * (o_NDE_bearing_force - o_NDE_bearing_mid) / 1000.0
        # XZ 平面
        Mxz_DE_mid = Fr_xz_DE * (o_DE_bearing_mid - o_DE_bearing_force) / 1000.0
        Mxz_DE_force = 0.0
        Mxz_NDE_force = 0.0
        Mxz_NDE_mid = Fr_xz_NDE * (o_NDE_bearing_force - o_NDE_bearing_mid) / 1000.0
    else: # gear_position == 'beyond_NDE'
        # 齿轮在NDE轴承外侧
        Mxy_gear1 =  0.0
        Mxy_gear2 = 0.0
        Mxz_gear1 = 0.0
        Mxz_gear2 = 0.0
        # XY 平面
        Mxy_NDE_force = (gear_force_radial * (o_NDE_bearing_force - o_gear_force) )/ 1000.0
        Mxy_DE_mid = Mxy_NDE_force / (o_DE_bearing_force - o_NDE_bearing_force) * abs(o_DE_bearing_force - o_DE_bearing_mid)    
        Mxy_DE_force = 0.0
        Mxy_NDE_mid = (gear_force_radial * (o_NDE_bearing_mid - o_gear_force) ) / 1000.0
        # XZ 平面
        Mxz_DE_mid = Fr_xz_DE * (o_DE_bearing_force - o_DE_bearing_mid) / 1000.0
        Mxz_DE_force = 0.0
        Mxz_NDE_force = gear_force_t * (o_NDE_bearing_force - o_gear_force) / 1000.0
        Mxz_NDE_mid = gear_force_t * (o_NDE_bearing_mid - o_gear_force) / 1000.0
    # 合成弯矩
    FrM_DE_mid = np.sqrt(Mxy_DE_mid**2 + Mxz_DE_mid**2)
    FrM_DE_force = np.sqrt(Mxy_DE_force**2 + Mxz_DE_force**2)
    FrM_gear1 = np.sqrt(Mxy_gear1**2 + Mxz_gear1**2)
    FrM_gear2 = np.sqrt(Mxy_gear2**2 + Mxz_gear2**2)
    FrM_NDE_force = np.sqrt(Mxy_NDE_force**2 + Mxz_NDE_force**2)
    FrM_NDE_mid = np.sqrt(Mxy_NDE_mid**2 + Mxz_NDE_mid**2)
    # --- 外部径向力产生的弯矩 (FR_ext_Mxy) ---
    if o_Ext_force_radial < o_DE_bearing_force:
        FR_Mxy_DE_force = Ext_force_radial * (o_DE_bearing_force - o_Ext_force_radial) / 1000.0
        FR_Mxy_gear2 = FR_extFr_xy_NDE * (o_gear_force - o_NDE_bearing_force) / 1000.0
        FR_Mxy_gear1 = FR_Mxy_gear2
        FR_Mxy_NDE_force = 0.0
        FR_Mxy_ext_radial_force = 0.0
        FR_Mxy_start = Ext_force_radial * (o_start - o_Ext_force_radial) / 1000.0
        if FR_Mxy_start <= 0:
            FR_Mxy_start = 0.0
        else:
            pass
    elif o_DE_bearing_force < o_Ext_force_radial < o_NDE_bearing_force:
        FR_Mxy_DE_force = 0.0
        FR_Mxy_NDE_force = 0.0
        FR_Mxy_ext_radial_force = FR_extFr_xy_DE * (o_Ext_force_radial - o_DE_bearing_force) / 1000.0
        FR_Mxy_start = 0.0
    else:
        FR_Mxy_DE_force = 0.0
        FR_Mxy_gear1 = 0.0
        FR_Mxy_gear2 = 0.0
        FR_Mxy_NDE_force = 0.0
        FR_Mxy_ext_radial_force = 0.0
        FR_Mxy_start = 0.0
    # --- 外部弯矩产生的弯矩 (B_ext_Mxy) ---
    B_Mxy_DE_mid = 0.0
    B_Mxy_DE_force = 0.0
    B_Mxy_gear1 = 0.0
    B_Mxy_gear2 = 0.0
    B_Mxy_NDE_force = 0.0
    B_Mxy_NDE_mid = 0.0
    B_Mxy_start = 0.0
    x_DE = o_DE_bearing_force
    x_NDE = o_NDE_bearing_force
    if o_Ext_bending <= 0:
        B_Mxy_DE_force = Ext_bending
        B_Mxy_NDE_force = 0.0
        B_Mxy_start = Ext_bending
        def interp_B_ext(pos):
            if pos <= x_DE:
                return Ext_bending
            elif pos >= x_NDE:
                return 0.0
            else:
                return Ext_bending * (x_NDE - pos) / (x_NDE - x_DE)
        B_Mxy_DE_mid = interp_B_ext(o_DE_bearing_mid)
        B_Mxy_gear1 = interp_B_ext(o_gear_force)
        B_Mxy_gear2 = B_Mxy_gear1
        B_Mxy_NDE_mid = interp_B_ext(o_NDE_bearing_mid)
    elif 0 < o_Ext_bending < x_DE:
        B_Mxy_DE_force = Ext_bending
        B_Mxy_start = 0.0
        B_Mxy_NDE_force = 0.0
        def interp_B_ext(pos):
            if pos < o_Ext_bending:
                return 0.0
            elif pos <= x_DE:
                return Ext_bending
            elif pos >= x_NDE:
                return 0.0
            else:
                return Ext_bending * (x_NDE - pos) / (x_NDE - x_DE)
        B_Mxy_DE_mid = interp_B_ext(o_DE_bearing_mid)
        B_Mxy_gear1 = interp_B_ext(o_gear_force)
        B_Mxy_gear2 = B_Mxy_gear1
        B_Mxy_NDE_mid = interp_B_ext(o_NDE_bearing_mid)
    else:
        pass  # 默认为 0
    result = {
        'Mxy_DE_bearing_mid': Mxy_DE_mid,
        'Mxy_DE_bearing_force': Mxy_DE_force,
        'Mxy_gear_force1': Mxy_gear1,
        'Mxy_gear_force2': Mxy_gear2,
        'Mxy_NDE_bearing_force': Mxy_NDE_force,
        'Mxy_NDE_bearing_mid': Mxy_NDE_mid,
        'Mxz_DE_bearing_mid': Mxz_DE_mid,
        'Mxz_DE_bearing_force': Mxz_DE_force,
        'Mxz_gear_force1': Mxz_gear1,
        'Mxz_gear_force2': Mxz_gear2,
        'Mxz_NDE_bearing_force': Mxz_NDE_force,
        'Mxz_NDE_bearing_mid': Mxz_NDE_mid,
        'FrM_DE_bearing_mid': FrM_DE_mid,
        'FrM_DE_bearing_force': FrM_DE_force,
        'FrM_gear_force1': FrM_gear1,
        'FrM_gear_force2': FrM_gear2,
        'FrM_NDE_bearing_force': FrM_NDE_force,
        'FrM_NDE_bearing_mid': FrM_NDE_mid,
        'FR_extMxy_DE_bearing_force': FR_Mxy_DE_force,
        'FR_extMxy_NDE_bearing_force': FR_Mxy_NDE_force,
        'FR_Mxy_ext_radial_force': FR_Mxy_ext_radial_force,
        'B_extMxy_start': B_Mxy_start,
        'B_extMxy_DE_bearing_mid': B_Mxy_DE_mid,
        'B_extMxy_DE_bearing_force': B_Mxy_DE_force,
        'B_extMxy_gear_force1': B_Mxy_gear1,
        'B_extMxy_gear_force2': B_Mxy_gear2,
        'B_extMxy_NDE_bearing_force': B_Mxy_NDE_force,
        'B_extMxy_NDE_bearing_mid': B_Mxy_NDE_mid,
        'Ext_bending': Ext_bending,
        'FR_Mxy_start': FR_Mxy_start,
        'Ext_force_axial': Ext_force_axial,
    }
    # P4a：多齿轮时用"每齿轮各自的支反力"逐载荷叠加，重算/补齐每个齿轮处的弯矩左右极限。
    # 单齿轮时返回空 dict —— **一个键都不改**（桌面/金标逐位不变）。
    result.update(_multigear_gear_moments(params))
    return result


def _multigear_gear_moments(params):
    """多齿轮：每个齿轮合力点处的弯矩左右极限（逐载荷叠加）。

    为什么需要它：原公式 `Mxy_gear_force1 = Fr_xy_DE · (o_gear − o_DE)/1000` 里的
    `Fr_xy_DE` 是**全部齿轮**的聚合反力，却只乘**一个**齿轮的力臂 —— 于是双齿轮时
    齿轮2 处没有拐点、齿轮1 处的值也不对（实测偏离线性叠加 10.7%）。

    正确写法（线性叠加 + 用"无载荷那一侧"的支反力形式）：
        左极限 = Σ_{x_j ≥ x_i} R_DE,j·(x_i − x_DE)/1000 + Σ_{x_j < x_i} R_NDE,j·(x_NDE − x_i)/1000
        右极限 = Σ_{x_j > x_i} R_DE,j·(x_i − x_DE)/1000 + Σ_{x_j ≤ x_i} R_NDE,j·(x_NDE − x_i)/1000
    左右之差 = R_NDE,i·(x_NDE − x_i) − R_DE,i·(x_i − x_DE) = **第 i 个齿轮自己的轴向力偶**
    （单齿轮时与原实现的两个表达式逐位相同，故单齿轮不受影响）。

    返回：{`Mxy_gear_force1/2` …（第 1 个齿轮沿用旧键名）, `Mxy_gear2_force1/2`, …}
    """
    loads = params.get('gear_per_load') or []
    if len(loads) <= 1:
        return {}
    o_DE = params['o_DE_bearing_force']
    o_NDE = params['o_NDE_bearing_force']
    out = {}
    for idx, gi in enumerate(loads, start=1):
        xi = float(gi['position'])
        l_xy = l_xz = 0.0
        r_xy = r_xz = 0.0
        for gj in loads:
            xj = float(gj['position'])
            arm_de = (xi - o_DE) / 1000.0
            arm_nde = (o_NDE - xi) / 1000.0
            if xj >= xi:
                l_xy += gj['Fr_xy_DE'] * arm_de
                l_xz += gj['Fr_xz_DE'] * arm_de
            else:
                l_xy += gj['Fr_xy_NDE'] * arm_nde
                l_xz += gj['Fr_xz_NDE'] * arm_nde
            if xj > xi:
                r_xy += gj['Fr_xy_DE'] * arm_de
                r_xz += gj['Fr_xz_DE'] * arm_de
            else:
                r_xy += gj['Fr_xy_NDE'] * arm_nde
                r_xz += gj['Fr_xz_NDE'] * arm_nde
        sfx = 'gear_force' if idx == 1 else f'gear{idx}_force'
        out[f'Mxy_{sfx}1'] = l_xy
        out[f'Mxz_{sfx}1'] = l_xz
        out[f'Mxy_{sfx}2'] = r_xy
        out[f'Mxz_{sfx}2'] = r_xz
        out[f'FrM_{sfx}1'] = np.sqrt(l_xy ** 2 + l_xz ** 2)
        out[f'FrM_{sfx}2'] = np.sqrt(r_xy ** 2 + r_xz ** 2)
    return out


def compute_bending_curves(params):
    # 在函数开头添加详细的位置参数输出
    log.debug("=== 弯矩图计算参数 ===")
    log.debug(f"o_DE_f: {params.get('o_DE_bearing_force')}")
    log.debug(f"o_NDE_f: {params.get('o_NDE_bearing_force')}") 
    log.debug(f"o_DE_mid: {params.get('o_DE_bearing_mid')}")
    log.debug(f"o_NDE_mid: {params.get('o_NDE_bearing_mid')}")
    log.debug(f"o_gear: {params.get('o_gear_force')}")
    log.debug(f"total_length: {params.get('total_length')}")
    log.debug("====================")


    # 提取关键位置参数
    o_DE_f = params['o_DE_bearing_force']
    o_NDE_f = params['o_NDE_bearing_force']
    o_DE_mid = params['o_DE_bearing_mid']
    o_NDE_mid = params['o_NDE_bearing_mid']
    total_length = params['total_length']
    o_gear = params['o_gear_force']
    o_ext_f = params['o_Ext_force_radial']
    o_ext_m = params['o_Ext_bending'] 
    o_start = 0.0
    o_end = total_length

    # 计算所有弯矩值
    calculated_moments = calculate_bending_moments(params)

    # 判断轴承中点配置 (case 1: o_DE_mid < o_DE_f and o_NDE_mid > o_NDE_f)
    #                    (case 2: o_DE_mid > o_DE_f and o_NDE_mid < o_NDE_f)
    if o_DE_mid < o_DE_f and o_NDE_mid > o_NDE_f:
        case = 1
    elif o_DE_mid > o_DE_f and o_NDE_mid < o_NDE_f:
        case = 2
    else:
        case = 1 # 默认或警告

    # 新增：判断齿轮位置
    # gear_position: 'between' (齿轮在两轴承之间) 或 'beyond_NDE' (齿轮在NDE轴承右侧)
    if o_gear < o_NDE_f: # <= 确保齿轮在NDE轴承处也视为在两轴承之间
        gear_position = 'between'
    else:
        gear_position = 'beyond_NDE'

  

    # ==============================
    # ✅ 重构：构建 fr_table - 根据 case 和 gear_position
    # ==============================

    # 初始化fr_table，包含起点和终点
    fr_table = [
        {'pos': 0.0, 'Mxy_Fr': 0.0, 'Mxz_Fr': 0.0, 'M_Fr': 0.0},
        {'pos': total_length, 'Mxy_Fr': 0.0, 'Mxz_Fr': 0.0, 'M_Fr': 0.0}
    ]

    # 根据case和gear_position确定哪些点需要被添加到fr_table
    # 这里直接构建，不再使用points_to_add集合

    if case == 1:
        # Case 1: o_DE_mid < o_DE_f and o_NDE_mid > o_NDE_f
        # 物理上弯矩为0的区域：0 到 o_DE_mid, o_NDE_mid 到 total_length
        # 关键计算点：o_DE_mid, o_DE_f, o_gear1, o_gear2 (如果gear_position是between), o_NDE_f, o_NDE_mid
        fr_table.extend([
            {'pos': o_DE_mid - 1e-4, 'Mxy_Fr': 0.0, 'Mxz_Fr': 0.0, 'M_Fr': 0.0}, # 辅助点，确保o_DE_mid前归零
            
        ])
        # 齿轮在两轴承之间
        if gear_position == 'between':
            fr_table.extend([
                {'pos': o_gear, 'Mxy_Fr': calculated_moments['Mxy_gear_force1'], 'Mxz_Fr': calculated_moments['Mxz_gear_force1'], 'M_Fr': calculated_moments['FrM_gear_force1']},
                {'pos': o_gear + 1e-4, 'Mxy_Fr': calculated_moments['Mxy_gear_force2'], 'Mxz_Fr': calculated_moments['Mxz_gear_force2'], 'M_Fr': calculated_moments['FrM_gear_force2']},
                {'pos': o_NDE_f, 'Mxy_Fr': 0.0, 'Mxz_Fr': 0.0, 'M_Fr': 0.0},
                {'pos': o_NDE_mid, 'Mxy_Fr': calculated_moments['Mxy_NDE_bearing_mid'], 'Mxz_Fr': calculated_moments['Mxz_NDE_bearing_mid'], 'M_Fr': calculated_moments['FrM_NDE_bearing_mid']},
                {'pos': o_NDE_mid + 1e-4, 'Mxy_Fr': 0.0, 'Mxz_Fr': 0.0, 'M_Fr': 0.0},  
                {'pos': o_DE_f, 'Mxy_Fr': 0.0, 'Mxz_Fr': 0.0, 'M_Fr': 0.0},
                {'pos': o_DE_mid, 'Mxy_Fr': calculated_moments['Mxy_DE_bearing_mid'], 'Mxz_Fr': calculated_moments['Mxz_DE_bearing_mid'], 'M_Fr': calculated_moments['FrM_DE_bearing_mid']},
            ])
        # 齿轮在NDE轴承外侧
        else:  # gear_position == 'beyond_NDE'
            # 如果齿轮在NDE之外，o_gear之前的区域插值，o_gear之后归零
            fr_table.extend([
                {'pos': o_DE_mid, 'Mxy_Fr': calculated_moments['Mxy_DE_bearing_mid'], 'Mxz_Fr': calculated_moments['Mxz_DE_bearing_mid'], 'M_Fr': calculated_moments['FrM_DE_bearing_mid']},
                {'pos': o_DE_f, 'Mxy_Fr': 0.0, 'Mxz_Fr': 0.0, 'M_Fr': 0.0},
                {'pos': o_gear, 'Mxy_Fr': 0.0, 'Mxz_Fr': 0.0, 'M_Fr': 0.0}, 
                {'pos': o_gear + 1e-4, 'Mxy_Fr': 0.0, 'Mxz_Fr': 0.0, 'M_Fr': 0.0},  
                {'pos': o_NDE_f, 'Mxy_Fr': calculated_moments['Mxy_NDE_bearing_force'], 'Mxz_Fr': calculated_moments['Mxz_NDE_bearing_force'], 'M_Fr': calculated_moments['FrM_NDE_bearing_force']},
                {'pos': o_NDE_mid, 'Mxy_Fr': calculated_moments['Mxy_NDE_bearing_mid'], 'Mxz_Fr': calculated_moments['Mxz_NDE_bearing_mid'], 'M_Fr': calculated_moments['FrM_NDE_bearing_mid']},
                    ])
            


    elif case == 2:
        # Case 2: o_DE_mid > o_DE_f and o_NDE_mid < o_NDE_f
        # 物理上弯矩为0的区域：0 到 o_DE_f, o_gear 到 total_length (如果gear_position是beyond_NDE)
        # 关键计算点：o_DE_f, o_DE_mid, o_gear1, o_gear2 (如果gear_position是between), o_NDE_mid, o_NDE_f
        fr_table.extend([
            {'pos': o_DE_f - 1e-4, 'Mxy_Fr': 0.0, 'Mxz_Fr': 0.0, 'M_Fr': 0.0}, # 辅助点，确保o_DE_f前归零
            {'pos': o_DE_f, 'Mxy_Fr': calculated_moments['Mxy_DE_bearing_force'], 'Mxz_Fr': calculated_moments['Mxz_DE_bearing_force'], 'M_Fr': calculated_moments['FrM_DE_bearing_force']},
            {'pos': o_DE_mid, 'Mxy_Fr': calculated_moments['Mxy_DE_bearing_mid'], 'Mxz_Fr': calculated_moments['Mxz_DE_bearing_mid'], 'M_Fr': calculated_moments['FrM_DE_bearing_mid']},
        ])
        # 只有在齿轮在两轴承之间时才添加齿轮点
        if gear_position == 'between':
            fr_table.extend([
                {'pos': o_gear, 'Mxy_Fr': calculated_moments['Mxy_gear_force1'], 'Mxz_Fr': calculated_moments['Mxz_gear_force1'], 'M_Fr': calculated_moments['FrM_gear_force1']},
                {'pos': o_gear + 1e-4, 'Mxy_Fr': calculated_moments['Mxy_gear_force2'], 'Mxz_Fr': calculated_moments['Mxz_gear_force2'], 'M_Fr': calculated_moments['FrM_gear_force2']},
            ])
        elif gear_position == 'beyond_NDE':
            # 如果齿轮在NDE之外，o_NDE_f之后的区域也应归零
            # 这里添加一个接近o_NDE_f的点，其值可能不为0（取决于支反力），然后是o_NDE_f后的0值点
            # 但更简单的方法是添加一个在o_gear之后的0值点
            # fr_table.append({'pos': o_gear - 1e-4, 'Mxy_Fr': calculated_moments['Mxy_gear1'], 'Mxz_Fr': calculated_moments['Mxz_gear1'], 'M_Fr': calculated_moments['FrM_gear']}) # 可能需要更仔细的计算
            fr_table.append({'pos': o_gear + 1e-4, 'Mxy_Fr': 0.0, 'Mxz_Fr': 0.0, 'M_Fr': 0.0}) # 齿轮之后归零
        fr_table.extend([
            {'pos': o_NDE_mid, 'Mxy_Fr': calculated_moments['Mxy_NDE_bearing_mid'], 'Mxz_Fr': calculated_moments['Mxz_NDE_bearing_mid'], 'M_Fr': calculated_moments['FrM_NDE_bearing_mid']},
            {'pos': o_NDE_f, 'Mxy_Fr': calculated_moments['Mxy_NDE_bearing_force'], 'Mxz_Fr': calculated_moments['Mxz_NDE_bearing_force'], 'M_Fr': calculated_moments['FrM_NDE_bearing_force']},
            
        ])


    # ==============================
    # P4a：多齿轮 —— 为第 2..N 个齿轮补入 ±1e-4 双点
    # 第 1 个齿轮的节点由上面的分支按旧结构写入（其值已在 calculate_bending_moments
    # 里被"逐载荷叠加"覆盖）；其余齿轮若不补节点，弯矩曲线在它们处就没有拐点。
    # 单齿轮时这段不执行 → fr_table 与改动前逐位一致。
    # ==============================
    _gear_loads = params.get('gear_per_load') or []
    for _idx in range(2, len(_gear_loads) + 1):
        _xg = float(_gear_loads[_idx - 1]['position'])
        if not (o_DE_f <= _xg <= o_NDE_f):
            continue          # 只处理两轴承之间的齿轮（与 between 分支同口径）
        _k = f'gear{_idx}_force'
        fr_table.extend([
            {'pos': _xg, 'Mxy_Fr': calculated_moments[f'Mxy_{_k}1'],
             'Mxz_Fr': calculated_moments[f'Mxz_{_k}1'],
             'M_Fr': calculated_moments[f'FrM_{_k}1']},
            {'pos': _xg + 1e-4, 'Mxy_Fr': calculated_moments[f'Mxy_{_k}2'],
             'Mxz_Fr': calculated_moments[f'Mxz_{_k}2'],
             'M_Fr': calculated_moments[f'FrM_{_k}2']},
        ])

    # 打印fr_table用于debug
    log.debug("fr_table内容 (重构后):")
    # 先排序以便查看
    fr_table_sorted_for_print = sorted(fr_table, key=lambda x: x['pos'])
    for i, entry in enumerate(fr_table_sorted_for_print):
        log.debug(f"  {i}: pos={entry['pos']:.2f}, Mxy_Fr={entry['Mxy_Fr']:.2f}, Mxz_Fr={entry['Mxz_Fr']:.2f}, M_Fr={entry['M_Fr']:.2f}")
    log.debug("")

    # 转换为数组并插值得到密集曲线
    fr_positions = np.array([d['pos'] for d in fr_table], dtype=np.float64)
    fr_Mxy = np.array([d['Mxy_Fr'] for d in fr_table], dtype=np.float64)
    fr_Mxz = np.array([d['Mxz_Fr'] for d in fr_table], dtype=np.float64)
    fr_M = np.array([d['M_Fr'] for d in fr_table], dtype=np.float64)


    sort_idx_fr = np.argsort(fr_positions)
    fr_positions_sorted = fr_positions[sort_idx_fr]
    fr_Mxy_sorted = fr_Mxy[sort_idx_fr]
    fr_Mxz_sorted = fr_Mxz[sort_idx_fr]
    fr_M_sorted = fr_M[sort_idx_fr]

    x_dense = np.linspace(0, total_length, 10000)
    
    # 处理 Mxy_Fr
    mask_Mxy = ~np.isnan(fr_Mxy_sorted)
    if len(fr_positions_sorted[mask_Mxy]) > 1:
        y_Mxy_Fr_dense = np.interp(x_dense, fr_positions_sorted[mask_Mxy], fr_Mxy_sorted[mask_Mxy])
    else:
        y_Mxy_Fr_dense = np.zeros_like(x_dense)

    # 处理 Mxz_Fr
    mask_Mxz = ~np.isnan(fr_Mxz_sorted)
    if len(fr_positions_sorted[mask_Mxz]) > 1:
        y_Mxz_Fr_dense = np.interp(x_dense, fr_positions_sorted[mask_Mxz], fr_Mxz_sorted[mask_Mxz])
    else:
        y_Mxz_Fr_dense = np.zeros_like(x_dense)

    # 处理 M_Fr (合成弯矩)
    mask_M = ~np.isnan(fr_M_sorted)
    if len(fr_positions_sorted[mask_M]) > 1:
        y_M_Fr_dense = np.interp(x_dense, fr_positions_sorted[mask_M], fr_M_sorted[mask_M])
    else:
        y_M_Fr_dense = np.zeros_like(x_dense)

    # ==============================
    # 构建主 data_table（仅用于外部弯矩和外部径向力）
    # ==============================
    data_table = []
    # data_table.append({'pos': 0.0, 'Mxy_B_ext_case1': calculated_moments['B_extMxy_start'], 'Mxy_B_ext_case2': calculated_moments['B_extMxy_start'], 'Mxy_FR_ext_case1': 0.0, 'Mxy_FR_ext_case2': 0.0})

    # 确定外部径向力位置与轴承的关系
    is_ext_before_DE = o_ext_f < o_DE_f
    is_ext_between_DE_NDE = o_DE_f < o_ext_f < o_NDE_f
    is_ext_after_NDE = o_ext_f > o_NDE_f

    # 处理外部径向力点
    if is_ext_before_DE:
        # 外部力在DE轴承左侧
        data_table.append({'pos': o_ext_f, 'Mxy_B_ext_case1': None, 'Mxy_B_ext_case2': None, 
                        'Mxy_FR_ext_case1': 0.0, 
                        'Mxy_FR_ext_case2': 0.0})
        data_table.append({'pos': o_ext_f - 1e-4, 'Mxy_B_ext_case1': None, 'Mxy_B_ext_case2': None, 
                        'Mxy_FR_ext_case1': 0.0, 'Mxy_FR_ext_case2': 0.0})
    elif is_ext_between_DE_NDE:
        # 外部力在DE和NDE轴承之间
        data_table.append({'pos': o_ext_f, 'Mxy_B_ext_case1': None, 'Mxy_B_ext_case2': None, 
                        'Mxy_FR_ext_case1': calculated_moments['FR_Mxy_ext_radial_force'], 'Mxy_FR_ext_case2': calculated_moments['FR_Mxy_ext_radial_force']})
        data_table.append({'pos': o_ext_f - 1e-4, 'Mxy_B_ext_case1': None, 'Mxy_B_ext_case2': None, 
                        'Mxy_FR_ext_case1': calculated_moments['FR_Mxy_ext_radial_force'], 'Mxy_FR_ext_case2': calculated_moments['FR_Mxy_ext_radial_force']})
    else:
        # 外部力在NDE轴承右侧
        data_table.append({'pos': o_ext_f, 'Mxy_B_ext_case1': None, 'Mxy_B_ext_case2': None, 
                        'Mxy_FR_ext_case1': 0.0, 'Mxy_FR_ext_case2': 0.0})
        data_table.append({'pos': o_ext_f - 1e-4, 'Mxy_B_ext_case1': None, 'Mxy_B_ext_case2': None, 
                        'Mxy_FR_ext_case1': 0.0, 'Mxy_FR_ext_case2': None})

    # 处理外部弯矩点
    data_table.append({'pos': o_ext_m - 1e-4, 'Mxy_B_ext_case1': 0.0, 'Mxy_B_ext_case2': 0.0, 'Mxy_FR_ext_case1': None, 'Mxy_FR_ext_case2': None})
    data_table.append({'pos': o_ext_m, 'Mxy_B_ext_case1': calculated_moments['Ext_bending'], 'Mxy_B_ext_case2': calculated_moments['Ext_bending'], 'Mxy_FR_ext_case1': None, 'Mxy_FR_ext_case2': None})

    # 根据case和外部力位置添加其他点
    if case == 1:
        # Case 1: o_DE_mid < o_DE_f and o_NDE_mid > o_NDE_f
        if is_ext_before_DE:
            # 外部力在DE轴承左侧
            data_table.extend([
               
                {'pos': o_DE_f, 'Mxy_B_ext_case1': calculated_moments['B_extMxy_DE_bearing_force'], 'Mxy_B_ext_case2': calculated_moments['B_extMxy_DE_bearing_force'], 
                'Mxy_FR_ext_case1': calculated_moments['FR_extMxy_DE_bearing_force'], 'Mxy_FR_ext_case2': 0.0},
                {'pos': o_NDE_f, 'Mxy_B_ext_case1': calculated_moments['B_extMxy_NDE_bearing_force'], 'Mxy_B_ext_case2': calculated_moments['B_extMxy_NDE_bearing_force'], 
                'Mxy_FR_ext_case1': 0.0, 'Mxy_FR_ext_case2': 0.0},
                {'pos':o_ext_f, 'Mxy_B_ext_case1': None, 'Mxy_B_ext_case2': None, 'Mxy_FR_ext_case1': 0.0, 'Mxy_FR_ext_case2': 0.0},
                {'pos': o_start, 'Mxy_B_ext_case1': calculated_moments['B_extMxy_start'], 'Mxy_B_ext_case2': calculated_moments['B_extMxy_start'], 'Mxy_FR_ext_case1': calculated_moments['FR_Mxy_start'], 'Mxy_FR_ext_case2': None},
            ])
        elif is_ext_between_DE_NDE:
            # 外部力在DE和NDE轴承之间
            data_table.extend([
               
                {'pos': o_DE_f, 'Mxy_B_ext_case1': calculated_moments['B_extMxy_DE_bearing_force'], 'Mxy_B_ext_case2': calculated_moments['B_extMxy_DE_bearing_force'], 
                'Mxy_FR_ext_case1': 0.0, 'Mxy_FR_ext_case2': 0.0},
                {'pos': o_ext_f, 'Mxy_B_ext_case1': calculated_moments['B_extMxy_DE_bearing_force'], 'Mxy_B_ext_case2': calculated_moments['B_extMxy_DE_bearing_force'], 
                'Mxy_FR_ext_case1': calculated_moments['FR_Mxy_ext_radial_force'], 'Mxy_FR_ext_case2': calculated_moments['FR_Mxy_ext_radial_force']},
                {'pos': o_NDE_f, 'Mxy_B_ext_case1': calculated_moments['B_extMxy_NDE_bearing_force'], 'Mxy_B_ext_case2': calculated_moments['B_extMxy_NDE_bearing_force'], 
                'Mxy_FR_ext_case1': 0.0, 'Mxy_FR_ext_case2': 0.0},
                {'pos': o_start, 'Mxy_B_ext_case1': calculated_moments['B_extMxy_start'], 'Mxy_B_ext_case2': calculated_moments['B_extMxy_start'], 'Mxy_FR_ext_case1': 0.0, 'Mxy_FR_ext_case2': 0.0},
               
            ])
        else:  # is_ext_after_NDE
            # 外部力在NDE轴承右侧
            data_table.extend([
                
                {'pos': o_DE_f, 'Mxy_B_ext_case1': calculated_moments['B_extMxy_DE_bearing_force'], 'Mxy_B_ext_case2': calculated_moments['B_extMxy_DE_bearing_force'], 
                'Mxy_FR_ext_case1': 0.0, 'Mxy_FR_ext_case2': 0.0},
                {'pos': o_NDE_f, 'Mxy_B_ext_case1': calculated_moments['B_extMxy_NDE_bearing_force'], 'Mxy_B_ext_case2': calculated_moments['B_extMxy_NDE_bearing_force'], 
                'Mxy_FR_ext_case1': 0.0, 'Mxy_FR_ext_case2': 0.0},
                {'pos': o_start, 'Mxy_B_ext_case1': calculated_moments['B_extMxy_start'], 'Mxy_B_ext_case2': calculated_moments['B_extMxy_start'], 'Mxy_FR_ext_case1': 0.0, 'Mxy_FR_ext_case2': 0.0},

            ])
    else:  # case == 2
        # Case 2: o_DE_mid > o_DE_f and o_NDE_mid < o_NDE_f
        if is_ext_before_DE:
            # 外部力在DE轴承左侧
            data_table.extend([
                 
                {'pos': o_DE_f, 'Mxy_B_ext_case1': calculated_moments['B_extMxy_DE_bearing_force'], 'Mxy_B_ext_case2': calculated_moments['B_extMxy_DE_bearing_force'], 
                'Mxy_FR_ext_case1': calculated_moments['FR_extMxy_DE_bearing_force'], 'Mxy_FR_ext_case2': 0.0},
                {'pos': o_NDE_f, 'Mxy_B_ext_case1': calculated_moments['B_extMxy_NDE_bearing_force'], 'Mxy_B_ext_case2': calculated_moments['B_extMxy_NDE_bearing_force'], 
                'Mxy_FR_ext_case1': 0.0, 'Mxy_FR_ext_case2': 0.0},
                {'pos': o_start, 'Mxy_B_ext_case1':calculated_moments['B_extMxy_start'], 'Mxy_B_ext_case2': calculated_moments['B_extMxy_start'], 'Mxy_FR_ext_case1': 0.0, 'Mxy_FR_ext_case2': calculated_moments['FR_Mxy_start']},

            ])
        elif is_ext_between_DE_NDE:
            # 外部力在DE和NDE轴承之间
            data_table.extend([
                {'pos': o_DE_f, 'Mxy_B_ext_case1': calculated_moments['B_extMxy_DE_bearing_force'], 'Mxy_B_ext_case2': calculated_moments['B_extMxy_DE_bearing_force'], 
                'Mxy_FR_ext_case1': 0.0, 'Mxy_FR_ext_case2': 0.0},
                {'pos': o_ext_f, 'Mxy_B_ext_case1': calculated_moments['B_extMxy_DE_bearing_force'], 'Mxy_B_ext_case2': calculated_moments['B_extMxy_DE_bearing_force'], 
                'Mxy_FR_ext_case1': 0.0, 'Mxy_FR_ext_case2': calculated_moments['FR_Mxy_ext_radial_force']},
                {'pos': o_NDE_f, 'Mxy_B_ext_case1': calculated_moments['B_extMxy_NDE_bearing_force'], 'Mxy_B_ext_case2': calculated_moments['B_extMxy_NDE_bearing_force'], 
                'Mxy_FR_ext_case1': 0.0, 'Mxy_FR_ext_case2': 0.0},
                {'pos': o_start, 'Mxy_B_ext_case1': calculated_moments['B_extMxy_start'], 'Mxy_B_ext_case2': calculated_moments['B_extMxy_start'], 'Mxy_FR_ext_case1': 0.0, 'Mxy_FR_ext_case2': 0.0},

            ])
        else:  # is_ext_after_NDE
            # 外部力在NDE轴承右侧
            data_table.extend([
                {'pos': o_DE_f - 1e-4, 'Mxy_B_ext_case1': calculated_moments['B_extMxy_DE_bearing_force'], 'Mxy_B_ext_case2': calculated_moments['B_extMxy_DE_bearing_force'], 
                'Mxy_FR_ext_case1': 0.0, 'Mxy_FR_ext_case2': 0.0},
                {'pos': o_DE_f, 'Mxy_B_ext_case1': calculated_moments['B_extMxy_DE_bearing_force'], 'Mxy_B_ext_case2': calculated_moments['B_extMxy_DE_bearing_force'], 
                'Mxy_FR_ext_case1': 0.0, 'Mxy_FR_ext_case2': 0.0},
                {'pos': o_gear, 'Mxy_B_ext_case1': calculated_moments['B_extMxy_gear_force1'], 'Mxy_B_ext_case2': calculated_moments['B_extMxy_gear_force1'], 
                'Mxy_FR_ext_case1': 0.0, 'Mxy_FR_ext_case2': 0.0},
                {'pos': o_NDE_f, 'Mxy_B_ext_case1': calculated_moments['B_extMxy_NDE_bearing_force'], 'Mxy_B_ext_case2': calculated_moments['B_extMxy_NDE_bearing_force'], 
                'Mxy_FR_ext_case1': 0.0, 'Mxy_FR_ext_case2': 0.0},
                {'pos': o_NDE_f + 1e-4, 'Mxy_B_ext_case1': calculated_moments['B_extMxy_NDE_bearing_force'], 'Mxy_B_ext_case2': calculated_moments['B_extMxy_NDE_bearing_force'], 
                'Mxy_FR_ext_case1': 0.0, 'Mxy_FR_ext_case2': 0.0},
                {'pos': o_start, 'Mxy_B_ext_case1': calculated_moments['B_extMxy_start'], 'Mxy_B_ext_case2': calculated_moments['B_extMxy_start'], 'Mxy_FR_ext_case1': 0.0, 'Mxy_FR_ext_case2': 0.0},

            ])

    data_table.append({'pos': total_length, 'Mxy_B_ext_case1': 0.0, 'Mxy_B_ext_case2': 0.0, 'Mxy_FR_ext_case1': 0.0, 'Mxy_FR_ext_case2': 0.0})

    # 打印data_table用于debug
    log.debug("data_table内容:")
    for i, entry in enumerate(data_table):
        log.debug(f"  {i}: pos={entry['pos']:.2f}, Mxy_B_ext_case1={entry['Mxy_B_ext_case1']}, Mxy_B_ext_case2={entry['Mxy_B_ext_case2']}, Mxy_FR_ext_case1={entry['Mxy_FR_ext_case1']}, Mxy_FR_ext_case2={entry['Mxy_FR_ext_case2']}")
    log.debug("")

    # 转换主表
    positions = np.array([d['pos'] for d in data_table], dtype=np.float64)
    Mxy_B_ext_case1 = np.array([d['Mxy_B_ext_case1'] for d in data_table], dtype=np.float64)
    Mxy_B_ext_case2 = np.array([d['Mxy_B_ext_case2'] for d in data_table], dtype=np.float64)
    Mxy_FR_ext_case1 = np.array([d['Mxy_FR_ext_case1'] for d in data_table], dtype=np.float64)
    Mxy_FR_ext_case2 = np.array([d['Mxy_FR_ext_case2'] for d in data_table], dtype=np.float64)

    sort_indices = np.argsort(positions)
    positions_sorted = positions[sort_indices]
    Mxy_B_ext_case1_sorted = Mxy_B_ext_case1[sort_indices]
    Mxy_B_ext_case2_sorted = Mxy_B_ext_case2[sort_indices]
    Mxy_FR_ext_case1_sorted = Mxy_FR_ext_case1[sort_indices]
    Mxy_FR_ext_case2_sorted = Mxy_FR_ext_case2[sort_indices]

    # 插值处理外部径向力
    mask1 = ~np.isnan(Mxy_FR_ext_case1_sorted)
    mask2 = ~np.isnan(Mxy_FR_ext_case2_sorted)
    if len(positions_sorted[mask1]) > 1:
        Mxy_FR_ext_case1_interp = np.interp(positions_sorted, positions_sorted[mask1], Mxy_FR_ext_case1_sorted[mask1])
    else:
        Mxy_FR_ext_case1_interp = np.zeros_like(positions_sorted)
    if len(positions_sorted[mask2]) > 1:
        Mxy_FR_ext_case2_interp = np.interp(positions_sorted, positions_sorted[mask2], Mxy_FR_ext_case2_sorted[mask2])
    else:
        Mxy_FR_ext_case2_interp = np.zeros_like(positions_sorted)

    # 插值处理外部弯矩
    mask_b1 = ~np.isnan(Mxy_B_ext_case1_sorted)
    mask_b2 = ~np.isnan(Mxy_B_ext_case2_sorted)
    if len(positions_sorted[mask_b1]) > 1:
        Mxy_B_ext_case1_interp = np.interp(positions_sorted, positions_sorted[mask_b1], Mxy_B_ext_case1_sorted[mask_b1])
    else:
        Mxy_B_ext_case1_interp = np.zeros_like(positions_sorted)
    if len(positions_sorted[mask_b2]) > 1:
        Mxy_B_ext_case2_interp = np.interp(positions_sorted, positions_sorted[mask_b2], Mxy_B_ext_case2_sorted[mask_b2])
    else:
        Mxy_B_ext_case2_interp = np.zeros_like(positions_sorted)

    # 选择外部弯矩曲线
    if o_ext_m < 0:
        Mxy_B_ext_sorted = Mxy_B_ext_case2_interp
    elif 0 <= o_ext_m <= o_DE_f:
        Mxy_B_ext_sorted = Mxy_B_ext_case1_interp
    else:
        Mxy_B_ext_sorted = np.where(positions_sorted >= o_ext_m, calculated_moments['Ext_bending'], 0.0)

    # 生成密集外部弯矩/径向力曲线
    y_Mxy_B_ext_dense = np.interp(x_dense, positions_sorted, Mxy_B_ext_sorted)
    y_Mxy_FR_ext_case1_dense = np.interp(x_dense, positions_sorted, Mxy_FR_ext_case1_interp)
    y_Mxy_FR_ext_case2_dense = np.interp(x_dense, positions_sorted, Mxy_FR_ext_case2_interp)
    y_Mxy_ext_radial_dense = y_Mxy_FR_ext_case1_dense + y_Mxy_FR_ext_case2_dense

    # ---- 纯计算结果返回（供绘图与后端应力计算共用）----
    return {
        'x_dense': x_dense,
        'y_Mxy_Fr_dense': y_Mxy_Fr_dense,
        'y_Mxz_Fr_dense': y_Mxz_Fr_dense,
        'y_M_Fr_dense': y_M_Fr_dense,
        'y_Mxy_ext_radial_dense': y_Mxy_ext_radial_dense,
        'y_Mxy_B_ext_dense': y_Mxy_B_ext_dense,
        'gear_position': gear_position,
        'o_DE_f': o_DE_f,
        'o_NDE_f': o_NDE_f,
        'o_DE_mid': o_DE_mid,
        'o_NDE_mid': o_NDE_mid,
        'o_gear': o_gear,
        'o_ext_f': o_ext_f,
        'o_ext_m': o_ext_m,
    }

